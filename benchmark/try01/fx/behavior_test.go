package jobs_test

import (
	"context"
	"errors"
	"fmt"
	"sync/atomic"
	"testing"
	"time"

	"example.org/jobs"
	"go.uber.org/fx"
)

var background = context.Background()

type backend struct {
	run   func(context.Context, string) error
	close func() error
}

func newBackend() *backend {
	return &backend{
		run:   func(context.Context, string) error { return nil },
		close: func() error { return nil },
	}
}

func (b *backend) Run(ctx context.Context, job string) error  { return b.run(ctx, job) }
func (b *backend) Close() error                               { return b.close() }
func (b *backend) open(context.Context) (jobs.Backend, error) { return b, nil }

func check(t *testing.T, got error, want error) {
	t.Helper()
	if !errors.Is(got, want) {
		t.Fatalf("got %v, want %v", got, want)
	}
}

func build(limit int, open jobs.Open, extra ...fx.Option) (*fx.App, jobs.Service) {
	var service jobs.Service
	app := fx.New(fx.NopLogger, fx.Supply(jobs.Config{Limit: limit}, open),
		jobs.Module(), fx.Populate(&service), fx.Options(extra...))
	return app, service
}

func start(t *testing.T, limit int, b *backend) (*fx.App, jobs.Service) {
	t.Helper()
	app, service := build(limit, b.open)
	ctx, cancel := context.WithCancel(background)
	defer cancel()
	check(t, app.Start(ctx), nil)
	return app, service
}

func run(service jobs.Service, ctx context.Context, job string) <-chan error {
	done := make(chan error, 1)
	go func() { done <- service.Run(ctx, job) }()
	return done
}

type marker struct{}

func TestLifecycle(t *testing.T) {
	var opened, closed, ran atomic.Int32
	closeErr := errors.New("failed to release backend")
	b := newBackend()
	b.close = func() error { closed.Add(1); return closeErr }
	b.run = func(context.Context, string) error { ran.Add(1); return nil }
	app, service := build(1, func(ctx context.Context) (jobs.Backend, error) {
		opened.Add(1)
		if ctx.Value(marker{}) != "startup" {
			return nil, errors.New("lost startup context")
		}
		return b, nil
	})
	check(t, app.Err(), nil)
	check(t, service.Run(background, "early"), jobs.ErrStopped)
	if opened.Load() != 0 {
		t.Fatal("opened before Start")
	}
	check(t, app.Start(context.WithValue(background, marker{}, "startup")), nil)
	if opened.Load() != 1 || closed.Load() != 0 {
		t.Fatal("expected one open backend")
	}
	check(t, service.Run(background, "ready"), nil)
	check(t, app.Stop(background), closeErr)
	check(t, service.Run(background, "late"), jobs.ErrStopped)
	if ran.Load() != 1 || closed.Load() != 1 {
		t.Fatal("wrong run or close count")
	}
}

func TestStartup(t *testing.T) {
	for _, limit := range []int{0, -1} {
		var opened atomic.Bool
		app, _ := build(limit, func(context.Context) (jobs.Backend, error) { opened.Store(true); return newBackend(), nil })
		if app.Start(background) == nil || opened.Load() {
			t.Fatalf("invalid limit %d", limit)
		}
	}

	failure := errors.New("startup failure")
	app, service := build(1, func(context.Context) (jobs.Backend, error) { return nil, failure })
	check(t, app.Err(), nil)
	check(t, app.Start(background), failure)
	check(t, service.Run(background, "failed"), jobs.ErrStopped)

	var closed atomic.Int32
	b := newBackend()
	b.close = func() error { closed.Add(1); return nil }
	app, service = build(1, b.open, fx.Invoke(func(lc fx.Lifecycle, _ jobs.Service) {
		lc.Append(fx.Hook{OnStart: func(context.Context) error { return failure }})
	}))
	check(t, app.Start(background), failure)
	if closed.Load() != 1 {
		t.Fatal("backend not released on rollback")
	}
	check(t, service.Run(background, "rolled back"), jobs.ErrStopped)
}

func TestExecution(t *testing.T) {
	failure := errors.New("bad job")
	var calls atomic.Int32
	b := newBackend()
	b.run = func(ctx context.Context, job string) error {
		switch calls.Add(1) {
		case 1:
			if job == "bad" {
				return failure
			}
		case 2:
			if job == "  nightly\n" && ctx.Err() == nil {
				return nil
			}
		}
		return fmt.Errorf("unexpected job %q", job)
	}
	app, service := start(t, 1, b)
	check(t, service.Run(background, "bad"), failure)
	check(t, service.Run(background, "  nightly\n"), nil)
	check(t, app.Stop(background), nil)
	if calls.Load() != 2 {
		t.Fatal("expected one call per job")
	}
}

func TestCapacity(t *testing.T) {
	entered := make(chan string, 2)
	release := make(chan struct{})
	var calls atomic.Int32
	b := newBackend()
	b.run = func(_ context.Context, job string) error {
		calls.Add(1)
		if job == "excess" {
			return errors.New("admitted excess work")
		}
		if job != "again" {
			entered <- job
			<-release
		}
		return nil
	}
	app, service := start(t, 2, b)
	first := run(service, background, "first")
	second := run(service, background, "second")
	if <-entered == <-entered {
		t.Fatal("duplicate job")
	}
	check(t, service.Run(background, "excess"), jobs.ErrBusy)
	close(release)
	check(t, <-first, nil)
	check(t, <-second, nil)
	check(t, service.Run(background, "again"), nil)
	check(t, app.Stop(background), nil)
	if calls.Load() != 3 {
		t.Fatal("unexpected backend call count")
	}
}

func TestCancellation(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.WithValue(background, marker{}, "caller"), time.Minute)
	defer cancel()
	entered := make(chan struct{})
	b := newBackend()
	b.run = func(jobCtx context.Context, job string) error {
		if job == "again" {
			return jobCtx.Err()
		}
		if job != "active" {
			return errors.New("admitted canceled work")
		}
		deadline, _ := jobCtx.Deadline()
		want, _ := ctx.Deadline()
		if jobCtx.Value(marker{}) != "caller" || !deadline.Equal(want) || jobCtx.Err() != nil {
			return errors.New("wrong job context")
		}
		close(entered)
		<-jobCtx.Done()
		return jobCtx.Err()
	}
	app, service := start(t, 1, b)
	expired, stop := context.WithDeadline(background, time.Now().Add(-time.Hour))
	defer stop()
	check(t, service.Run(expired, "expired"), context.DeadlineExceeded)
	done := run(service, ctx, "active")
	<-entered
	cancel()
	check(t, <-done, context.Canceled)
	check(t, service.Run(ctx, "canceled"), context.Canceled)
	check(t, service.Run(background, "again"), nil)
	check(t, app.Stop(background), nil)
}

func TestShutdown(t *testing.T) {
	entered := make(chan struct{}, 2)
	canceled := make(chan struct{}, 2)
	release := make(chan struct{})
	var finished, closed atomic.Int32
	b := newBackend()
	b.run = func(ctx context.Context, job string) error {
		if job == "late" {
			return errors.New("admitted late job")
		}
		entered <- struct{}{}
		<-ctx.Done()
		canceled <- struct{}{}
		<-release
		finished.Add(1)
		return ctx.Err()
	}
	b.close = func() error {
		closed.Add(1)
		if finished.Load() != 2 {
			return errors.New("closed before drain")
		}
		return nil
	}
	app, service := start(t, 2, b)
	first := run(service, background, "a")
	second := run(service, background, "b")
	<-entered
	<-entered
	stopped := make(chan error, 1)
	go func() { stopped <- app.Stop(background) }()
	<-canceled
	<-canceled
	check(t, service.Run(background, "late"), jobs.ErrStopped)
	select {
	case <-stopped:
		t.Fatal("Stop returned with jobs active")
	case <-first:
		t.Fatal("Run returned before backend finished")
	case <-second:
		t.Fatal("Run returned before backend finished")
	default:
	}
	close(release)
	check(t, <-first, context.Canceled)
	check(t, <-second, context.Canceled)
	check(t, <-stopped, nil)
	if closed.Load() != 1 {
		t.Fatal("expected one close")
	}
}

func TestIsolation(t *testing.T) {
	a, b := newBackend(), newBackend()
	failure := errors.New("backend A")
	a.run = func(context.Context, string) error { return failure }
	var closed atomic.Bool
	b.close = func() error { closed.Store(true); return nil }
	first, left := start(t, 1, a)
	second, right := start(t, 3, b)
	check(t, left.Run(background, "same"), failure)
	check(t, right.Run(background, "same"), nil)
	check(t, first.Stop(background), nil)
	if closed.Load() {
		t.Fatal("other app closed")
	}
	check(t, right.Run(background, "same"), nil)
	check(t, second.Stop(background), nil)
	if !closed.Load() {
		t.Fatal("second backend leaked")
	}
}
