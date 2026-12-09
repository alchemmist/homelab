//go:build linux

package main

import (
	"fmt"
	"io"
	"net"
	"os"
	"syscall"
	"time"
)

func launch() error {
	if len(os.Args) != 1 {
		return fmt.Errorf("unexpected native launcher arguments")
	}
	fd, err := syscall.Open("/run/vpn-owner/writer.lock", syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_RDONLY, 0)
	if err != nil {
		return err
	}
	defer syscall.Close(fd)
	var st syscall.Stat_t
	if err = syscall.Fstat(fd, &st); err != nil {
		return err
	}
	if fd < 3 || st.Mode != syscall.S_IFREG|0444 || st.Uid != 0 || st.Nlink != 1 {
		return fmt.Errorf("unsafe lock")
	}
	if err = syscall.Flock(fd, syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		return err
	}
	conn, err := net.DialTimeout("unixpacket", "/run/vpn-owner/native-admission.sock", time.Second)
	if err != nil {
		return err
	}
	defer conn.Close()
	if err = conn.SetDeadline(time.Now().Add(5 * time.Second)); err != nil {
		return err
	}
	if _, err = io.WriteString(conn, "LOCKED\n"); err != nil {
		return err
	}
	var b [32]byte
	n, err := conn.Read(b[:])
	if err != nil {
		return err
	}
	if string(b[:n]) != "EXEC\n" {
		return fmt.Errorf("no native exec admission")
	}
	if err = conn.Close(); err != nil {
		return err
	}
	return syscall.Exec("/app/x-ui", []string{"/app/x-ui"}, os.Environ())
}
func main() {
	if err := launch(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
