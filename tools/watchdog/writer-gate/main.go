//go:build linux

// Candidate launcher for the two fixed NL writer entrypoints. Never creates,
// replaces or unlinks the interlock. Mount the same file read-only in both roots.
package main

import (
	"fmt"
	"os"
	"syscall"
)

func launch(role string) error {
	binary := "/app/x-ui"
	if role == "cluster" {
		binary = "/app/DockerEntrypoint.sh"
	} else if role != "native" {
		return fmt.Errorf("unknown writer role")
	}
	const path = "/run/vpn-owner/writer.lock"
	fd, err := syscall.Open(path, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return err
	}
	defer syscall.Close(fd)
	var stat syscall.Stat_t
	if err = syscall.Fstat(fd, &stat); err != nil {
		return err
	}
	if fd < 3 || stat.Mode&syscall.S_IFMT != syscall.S_IFREG || stat.Uid != 0 || stat.Mode&022 != 0 || stat.Nlink != 1 {
		return fmt.Errorf("unsafe writer interlock")
	}
	if err = syscall.Flock(fd, syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		return fmt.Errorf("writer interlock not acquired: %w", err)
	}
	// Deliberately not CLOEXEC: the application must retain this open description.
	return syscall.Exec(binary, []string{binary}, os.Environ())
}
func main() {
	if len(os.Args) != 2 {
		os.Exit(2)
	}
	if err := launch(os.Args[1]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
