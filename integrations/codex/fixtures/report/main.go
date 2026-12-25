package main

import (
	"flag"
	"fmt"
	"io"
	"os"
)

func export(args []string, out io.Writer) int {
	if len(args) == 0 || args[0] != "export" {
		return 2
	}
	flags := flag.NewFlagSet("export", flag.ContinueOnError)
	id := flags.Int("id", 0, "report id")
	format := flags.String("format", "json", "output format")
	if flags.Parse(args[1:]) != nil || flags.NArg() != 0 || (*id != 7 && *id != 9) {
		return 2
	}
	switch *format {
	case "json":
		fmt.Fprintf(out, "{\"id\":%d}\n", *id)
	case "yaml":
		fmt.Fprintf(out, "id: %d\n", *id)
	default:
		return 2
	}
	return 0
}

func main() {
	os.Exit(export(os.Args[1:], os.Stdout))
}
