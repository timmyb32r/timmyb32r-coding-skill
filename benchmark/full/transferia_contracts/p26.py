"""Verify interoperation with the published Tink template through public streams."""


def contract(number):
    return (
        """Expose ParseKey(model.SecretString) (*Key, error) from the endpoint hex key, NewEncryptingWriter(
io.WriteCloser, *Key) io.WriteCloser, NewDecryptingReader(io.Reader, *Key) (io.Reader, error) and
NewReaderAt(io.ReaderAt, int64, *Key) (*ReaderAt, error). ReaderAt supports io.ReaderAt and Size() int64;
the input size is ciphertext length. The model package is github.com/transferia/transferia/pkg/abstract/model.
For interoperability the installed github.com/tink-crypto/tink-go/v2/streamingaead package exposes
AES256GCMHKDF1MBKeyTemplate(). Use empty associated data in both directions.""",
        "",
        r"""package encryption_test

import (
    "bytes"
    "crypto/rand"
    "encoding/hex"
    "io"
    "strconv"
    "testing"

    "github.com/stretchr/testify/require"
    "github.com/tink-crypto/tink-go/v2/insecurecleartextkeyset"
    gcm "github.com/tink-crypto/tink-go/v2/proto/aes_gcm_hkdf_streaming_go_proto"
    tinkpb "github.com/tink-crypto/tink-go/v2/proto/tink_go_proto"
    "github.com/tink-crypto/tink-go/v2/streamingaead"
    "github.com/transferia/transferia/pkg/abstract/model"
    "google.golang.org/protobuf/proto"
    enc "$MODULE"
)

type buffer struct{ bytes.Buffer }
func (*buffer) Close() error { return nil }

func TestContractTinkStreams(t *testing.T) {
    material := make([]byte, 32)
    _, err := rand.Read(material)
    require.NoError(t, err)
    key, err := enc.ParseKey(model.SecretString(hex.EncodeToString(material)))
    require.NoError(t, err)
    template := streamingaead.AES256GCMHKDF1MBKeyTemplate()
    format := new(gcm.AesGcmHkdfStreamingKeyFormat)
    require.NoError(t, proto.Unmarshal(template.GetValue(), format))
    serialized, err := proto.Marshal(&gcm.AesGcmHkdfStreamingKey{Params: format.GetParams(), KeyValue: material})
    require.NoError(t, err)
    handle := insecurecleartextkeyset.KeysetHandle(&tinkpb.Keyset{
        PrimaryKeyId: 1,
        Key: []*tinkpb.Keyset_Key{{
            KeyData: &tinkpb.KeyData{TypeUrl: template.GetTypeUrl(), Value: serialized,
                KeyMaterialType: tinkpb.KeyData_SYMMETRIC},
            Status: tinkpb.KeyStatusType_ENABLED, KeyId: 1, OutputPrefixType: template.GetOutputPrefixType(),
        }},
    })
    standard, err := streamingaead.New(handle)
    require.NoError(t, err)
    payload := bytes.Repeat([]byte("row-0123456789"), 120000)
    out := new(buffer)
    writer := enc.NewEncryptingWriter(out, key)
    _, err = writer.Write(payload)
    require.NoError(t, err)
    require.NoError(t, writer.Close())
    decoder, err := standard.NewDecryptingReader(bytes.NewReader(out.Bytes()), nil)
    require.NoError(t, err)
    decoded, err := io.ReadAll(decoder)
    require.NoError(t, err)
    require.Equal(t, payload, decoded)

    var data bytes.Buffer
    external, err := standard.NewEncryptingWriter(&data, nil)
    require.NoError(t, err)
    _, err = external.Write(payload)
    require.NoError(t, err)
    require.NoError(t, external.Close())
    reader, err := enc.NewDecryptingReader(bytes.NewReader(data.Bytes()), key)
    require.NoError(t, err)
    decoded, err = io.ReadAll(reader)
    require.NoError(t, err)
    require.Equal(t, payload, decoded)
    ranges, err := enc.NewReaderAt(bytes.NewReader(data.Bytes()), int64(data.Len()), key)
    require.NoError(t, err)
    require.Equal(t, int64(len(payload)), ranges.Size())
    for _, offset := range []int{0, 1<<20 - 100, len(payload) - 1024, len(payload) - 512} {
        t.Run(strconv.Itoa(offset), func(t *testing.T) {
            t.Parallel()
            part := make([]byte, 1024)
            end := min(offset+len(part), len(payload))
            n, err := ranges.ReadAt(part, int64(offset))
            require.Equal(t, end-offset, n)
            require.Equal(t, payload[offset:end], part[:n])
            if n < len(part) {
                require.Error(t, err)
                return
            }
            if end == len(payload) && err == io.EOF {
                return
            }
            require.NoError(t, err)
        })
    }
}
""",
    )
