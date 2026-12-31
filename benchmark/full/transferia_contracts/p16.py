"""Check the real Kubernetes backend with a local API and the isolated kind guest."""


def contract(number):
    interface = """Provide func DiagnosticRunPod(ctx context.Context, kubeconfig, name, image string,
command, args []string, env map[string]string, timeout time.Duration) ([]byte, error) in the container
package. Use the same common launch settings as normal container execution. Load the indicated kubeconfig,
run one pod in the default namespace with restart policy Never, collect its logs to completion and delete
the pod on completion or timeout. Return timeout and client errors. Tests run against a local Kubernetes API
double and a separate real kind cluster."""
    adapter = r"""package container

import (
	"context"
	"io"
	"time"

	corev1 "k8s.io/api/core/v1"
)

func DiagnosticRunPod(ctx context.Context, kubeconfig, name, image string,
	command, args []string, env map[string]string, timeout time.Duration) ([]byte, error) {
	runner, err := NewK8sWrapperFromKubeconfig(kubeconfig)
	if err != nil {
		return nil, err
	}
	out, _, err := runner.Run(ctx, ContainerOpts{
		Namespace: "default", PodName: name, Image: image, Command: command, Args: args,
		Env: env, Timeout: timeout, RestartPolicy: corev1.RestartPolicyNever,
	})
	if err != nil {
		return nil, err
	}
	return io.ReadAll(out)
}
"""
    tests = r"""package container_test

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"

	container "$MODULE"
	"github.com/stretchr/testify/require"
	corev1 "k8s.io/api/core/v1"
)

func config(t *testing.T, data []byte) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "kubeconfig")
	require.NoError(t, os.WriteFile(path, data, 0600))
	return path
}

func TestContractPod(t *testing.T) {
	for _, pending := range []bool{false, true} {
		var deleted atomic.Bool
		var created atomic.Pointer[corev1.Pod]
		submitted := make(chan corev1.Pod, 1)
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set("Content-Type", "application/json")
			switch {
			case r.Method == "POST" && r.URL.Path == "/api/v1/namespaces/default/pods":
				var pod corev1.Pod
				if err := json.NewDecoder(r.Body).Decode(&pod); err != nil {
					http.Error(w, err.Error(), 400)
					return
				}
				submitted <- pod
				pod.UID = "created-pod"
				created.Store(&pod)
				json.NewEncoder(w).Encode(pod)
			case r.Method == "GET" && r.URL.Path == "/api/v1/namespaces/default/pods/worker":
				pod := created.Load()
				if pod == nil {
					http.NotFound(w, r)
					return
				}
				pod = pod.DeepCopy()
				phase := corev1.PodSucceeded
				if pending {
					phase = corev1.PodPending
				}
				pod.Status.Phase = phase
				json.NewEncoder(w).Encode(pod)
			case r.Method == "GET" && r.URL.Path == "/api/v1/namespaces/default/pods/worker/log":
				w.Header().Set("Content-Type", "text/plain")
				fmt.Fprint(w, "first\nsecond\n")
			case r.Method == "DELETE" && r.URL.Path == "/api/v1/namespaces/default/pods/worker":
				deleted.Store(true)
				fmt.Fprint(w, "{}")
			default:
				http.NotFound(w, r)
			}
		}))
		defer server.Close()
		kubeconfig := config(t, []byte(fmt.Sprintf(`apiVersion: v1
kind: Config
clusters:
- name: local
  cluster: {server: %s}
contexts:
- name: local
  context: {cluster: local, user: test}
current-context: local
users:
- name: test
  user: {}
`, server.URL)))
		timeout := 10 * time.Second
		if pending {
			timeout = 100 * time.Millisecond
		}
		ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		defer cancel()
		out, err := container.DiagnosticRunPod(ctx, kubeconfig, "worker", "busybox", []string{"echo"},
			[]string{"hello"}, map[string]string{"MODE": "small"}, timeout)
		require.True(t, deleted.Load())
		if pending {
			require.Error(t, err)
			require.NoError(t, ctx.Err())
		} else {
			require.NoError(t, err)
			require.Equal(t, "first\nsecond\n", string(out))
		}
		select {
		case pod := <-submitted:
			require.Equal(t, "worker", pod.Name)
			require.Equal(t, corev1.RestartPolicyNever, pod.Spec.RestartPolicy)
			require.Len(t, pod.Spec.Containers, 1)
			c := pod.Spec.Containers[0]
			require.Equal(t, "busybox", c.Image)
			require.Equal(t, []string{"echo"}, c.Command)
			require.Equal(t, []string{"hello"}, c.Args)
			require.Contains(t, c.Env, corev1.EnvVar{Name: "MODE", Value: "small"})
		default:
			t.Fatal("no pod created")
		}
	}
}

func TestIntegration_RunPod(t *testing.T) {
	if testing.Short() || os.Getenv("TEST_KUBERNETES_INTEGRATION") != "1" {
		t.Skip("requires the isolated kind guest")
	}
	const cluster = "integration-test-cluster"
	create := exec.CommandContext(context.Background(), "kind", "create", "cluster", "--name", cluster, "--wait", "90s")
	output, err := create.CombinedOutput()
	require.NoError(t, err, "Failed to create Kind cluster: %s", output)
	t.Cleanup(func() {
		output, err := exec.Command("kind", "delete", "cluster", "--name", cluster).CombinedOutput()
		require.NoError(t, err, "%s", output)
	})
	data, err := exec.CommandContext(context.Background(), "kind", "get", "kubeconfig", "--name", cluster).Output()
	require.NoError(t, err)
	out, err := container.DiagnosticRunPod(context.Background(), config(t, data), "integration-pod", "busybox",
		[]string{"sh", "-c"}, []string{"echo $MESSAGE"}, map[string]string{"MESSAGE": "hello-pod"}, 60*time.Second)
	require.NoError(t, err)
	require.Equal(t, "hello-pod\n", string(out))
}
"""
    return interface, adapter, tests
