package relay

import (
	"bytes"
	"context"
	"io"
	"net"
	"os"
	"os/exec"
	"testing"
	"time"
)

// Only a separately compiled test relay can dial this private listener.
func TestDuplex(t *testing.T) {
	d := os.Getenv("RELAY_TEST_DIR")
	if d == "" {
		t.Skip("run native/build-relay.sh")
	}
	l, err := net.Listen("unix", d+"/socket")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	bad := exec.CommandContext(ctx, d+"/test-relay", "unexpected")
	if out, err := bad.CombinedOutput(); err == nil || bad.ProcessState.ExitCode() != 2 || len(out) != 0 {
		t.Fatal("argument accepted")
	}
	src := bytes.Repeat([]byte("source\x00世界\n"), 125000)
	reply := bytes.Repeat([]byte("other\x00\n"), 200000)
	done := make(chan error, 1)
	go func() {
		c, e := l.Accept()
		if e != nil {
			done <- e
			return
		}
		defer c.Close()
		c.SetDeadline(time.Now().Add(15 * time.Second))
		// Force backpressure in both directions, then reply after client's EOF.
		if _, e = c.Write(reply); e != nil {
			done <- e
			return
		}
		got, e := io.ReadAll(c)
		if e == nil && !bytes.Equal(got, src) {
			e = io.ErrUnexpectedEOF
		}
		if e == nil {
			_, e = c.Write([]byte("final\n"))
		}
		done <- e
	}()
	cmd := exec.CommandContext(ctx, d+"/test-relay")
	cmd.Stdin = bytes.NewReader(src)
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatal(err)
	}
	if err = <-done; err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(out, append(reply, []byte("final\n")...)) {
		t.Fatal("reply truncated or polluted")
	}
}
