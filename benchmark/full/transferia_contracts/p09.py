"""Public behavior checks for Transferia P09. """


def contract(number):
    return (
        r"""Expose func DiagnosticChunkReader(source io.ReadCloser, size int) interface {
    ReadNextChunk() error
    Data() []byte
    IsEOF() bool
    Offset() int64
    Close() error
}.
Use the real streaming reader. Each ReadNextChunk must fill the requested chunk of size bytes
across short reads unless the source returns an error or EOF. Keep bytes returned with io.EOF,
mark the end of input and return nil. Data reports all unconsumed bytes, including bytes buffered
by earlier calls. Offset counts bytes consumed from the source. Closing the reader releases the input.
Keep registry/proto.NewProtoReader(src *s3.S3Source, logger log.Logger, session *session.Session,
metrics *stats.SourceStats) (reader.Reader, error) and its Read operation. The tests supply
an in-memory S3 endpoint. Both ordinary protobuf messages and framed protoseq streams must
deliver the decoded fields in order, even when a frame is larger than a read block.
""",
        r"""package reader

import (
    "io"
    "github.com/transferia/transferia/internal/logger"
)

func DiagnosticChunkReader(source io.ReadCloser, size int) interface {
    ReadNextChunk() error
    Data() []byte
    IsEOF() bool
    Offset() int64
    Close() error
} {
    return NewChunkReader(source, size, logger.Log)
}
""",
        r"""package reader_test

import (
    "bytes"
    "context"
    "encoding/binary"
    "encoding/hex"
    "errors"
    "io"
    "net/http"
    "net/http/httptest"
    "strings"
    "testing"
    "time"

    "github.com/aws/aws-sdk-go/aws"
    "github.com/aws/aws-sdk-go/aws/credentials"
    "github.com/aws/aws-sdk-go/aws/session"
    "github.com/stretchr/testify/require"
    "github.com/transferia/transferia/internal/logger"
    "github.com/transferia/transferia/library/go/core/metrics/solomon"
    "github.com/transferia/transferia/pkg/abstract"
    "github.com/transferia/transferia/pkg/parsers/registry/protobuf/protoparser"
    "github.com/transferia/transferia/pkg/providers/s3"
    "github.com/transferia/transferia/pkg/providers/s3/pusher"
    subject "$MODULE"
    protoreader "$MODULE/registry/proto"
    "github.com/transferia/transferia/pkg/stats"
    "google.golang.org/protobuf/encoding/protowire"
    pb "google.golang.org/protobuf/proto"
    "google.golang.org/protobuf/types/descriptorpb"
)

type shortReader struct {
    source *strings.Reader
    closed bool
    failure error
}

func (r *shortReader) Read(buf []byte) (int, error) {
    if r.failure != nil {
        return 0, r.failure
    }
    n, err := r.source.Read(buf[:min(2, len(buf))])
    if r.source.Len() == 0 {
        return n, io.EOF
    }
    return n, err
}

func (r *shortReader) Close() error {
    r.closed = true
    return nil
}

func TestContractChunksAndFinalBytes(t *testing.T) {
    source := &shortReader{source: strings.NewReader("abcde")}
    reader := subject.DiagnosticChunkReader(source, 4)
    require.NoError(t, reader.ReadNextChunk())
    require.Equal(t, "abcd", string(reader.Data()))
    require.Equal(t, int64(4), reader.Offset())
    require.False(t, reader.IsEOF())
    require.NoError(t, reader.ReadNextChunk())
    require.Equal(t, "abcde", string(reader.Data()))
    require.Equal(t, int64(5), reader.Offset())
    require.True(t, reader.IsEOF())
    require.NoError(t, reader.Close())
    require.True(t, source.closed)
}

func TestContractReadError(t *testing.T) {
    failure := errors.New("source failed")
    source := &shortReader{failure: failure}
    reader := subject.DiagnosticChunkReader(source, 7)
    require.ErrorIs(t, reader.ReadNextChunk(), failure)
    require.False(t, reader.IsEOF())
    require.Equal(t, int64(0), reader.Offset())
    require.NoError(t, reader.Close())
    require.True(t, source.closed)
}

type memoryObject []byte

func (data memoryObject) RoundTrip(request *http.Request) (*http.Response, error) {
    response := httptest.NewRecorder()
    http.ServeContent(response, request, "rows", time.Unix(42, 0), bytes.NewReader(data))
    return response.Result(), nil
}

func readLabels(t *testing.T, data []byte, mode protoparser.MessagePackageType) []string {
    t.Helper()
    client := &http.Client{Transport: memoryObject(data)}
    config := aws.NewConfig().WithRegion("us-east-1").WithEndpoint("https://s3.invalid").
        WithHTTPClient(client).WithS3ForcePathStyle(true).WithCredentials(credentials.AnonymousCredentials)
    sess, err := session.NewSession(config)
    require.NoError(t, err)
    row := &descriptorpb.DescriptorProto{
        Name: pb.String("Row"),
        Field: []*descriptorpb.FieldDescriptorProto{
            {Name: pb.String("label"), Number: pb.Int32(1),
                Label: descriptorpb.FieldDescriptorProto_LABEL_OPTIONAL.Enum(),
                Type: descriptorpb.FieldDescriptorProto_TYPE_STRING.Enum()},
            {Name: pb.String("padding"), Number: pb.Int32(2),
                Label: descriptorpb.FieldDescriptorProto_LABEL_OPTIONAL.Enum(),
                Type: descriptorpb.FieldDescriptorProto_TYPE_BYTES.Enum()},
        },
    }
    descriptor, err := pb.Marshal(&descriptorpb.FileDescriptorSet{
        File: []*descriptorpb.FileDescriptorProto{{
            Name: pb.String("row.proto"), Syntax: pb.String("proto3"),
            MessageType: []*descriptorpb.DescriptorProto{row},
        }},
    })
    require.NoError(t, err)
    source := &s3.S3Source{
        Bucket: "examples", TableName: "rows",
        OutputSchema: []abstract.ColSchema{{ColumnName: "label", DataType: "utf8"}},
        Format: s3.Format{ProtoParser: &s3.ProtoSetting{
            DescFile: descriptor, MessageName: "Row", PackageType: mode,
            IncludeColumns: []protoparser.ColParams{protoparser.RequiredColumn("label")},
        }},
    }
    metrics := stats.NewSourceStats(solomon.NewRegistry(solomon.NewRegistryOpts()))
    reader, err := protoreader.NewProtoReader(source, logger.Log, sess, metrics)
    require.NoError(t, err)
    var labels []string
    sink := pusher.NewSyncPusher(func(items []abstract.ChangeItem) error {
        for _, item := range items {
            require.Equal(t, []string{"label"}, item.ColumnNames)
            require.Len(t, item.ColumnValues, 1)
            labels = append(labels, item.ColumnValues[0].(string))
        }
        return nil
    })
    require.NoError(t, reader.Read(context.Background(), "rows", sink))
    return labels
}

func TestContractProtobufFrames(t *testing.T) {
    one := protowire.AppendString(protowire.AppendTag(nil, 1, protowire.BytesType), "one")
    two := protowire.AppendString(protowire.AppendTag(nil, 1, protowire.BytesType), "two")
    require.Equal(t, []string{"one"}, readLabels(t, one, protoparser.PackageTypeSingleMsg))

    // Protoseq frames have a little-endian length and a 32-byte synchronization marker.
    marker, err := hex.DecodeString("1FF7F77EBEA65E9E37A6F62EFEAE47A7B76EBFAF169E9F37F657F766A706AFF7")
    require.NoError(t, err)
    frame := func(data, message []byte) []byte {
        data = binary.LittleEndian.AppendUint32(data, uint32(len(message)))
        return append(append(data, message...), marker...)
    }
    small := frame(frame(nil, one), two)
    expected := readLabels(t, small, protoparser.PackageTypeProtoseq)
    require.Equal(t, []string{"one", "two"}, expected)

    // A single record exceeds the default read block, so the unfinished suffix must grow.
    padded := protowire.AppendBytes(protowire.AppendTag(one, 2, protowire.BytesType), make([]byte, 21<<20))
    stream := frame(frame(nil, padded), two)
    require.Equal(t, expected, readLabels(t, stream, protoparser.PackageTypeProtoseq))
}
""",
    )
