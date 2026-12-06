/* Linux only. One fixed controller, fixed sockets and fixed arguments. No
 * shell. PID and socket FDs survive exec; the controller inherits neither root
 * nor caps.
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <linux/capability.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#define PUBLIC "91.189.82.238"
#define OWNER "/run/vpn-owner/"
#define BINARY "/usr/local/bin/traefik"
static const struct endpoint {
  const char *name, *ip;
  int type, port;
} endpoints[] = {{"web", PUBLIC, SOCK_STREAM, 80},
                 {"sharedweb", PUBLIC, SOCK_STREAM, 443},
                 {"dns-tcp", PUBLIC, SOCK_STREAM, 32053},
                 {"vpn-tcp-a", PUBLIC, SOCK_STREAM, 32083},
                 {"vpn-tcp-b", PUBLIC, SOCK_STREAM, 32084},
                 {"vpn-udp-443", PUBLIC, SOCK_DGRAM, 443},
                 {"wg", PUBLIC, SOCK_DGRAM, 32085},
                 {"awg", PUBLIC, SOCK_DGRAM, 32086},
                 {"websecure", "127.0.0.1", SOCK_STREAM, 49544}};
enum { COUNT = sizeof endpoints / sizeof endpoints[0] };
static void fail(const char *msg) {
  perror(msg);
  _exit(126);
}
static int admitted(void) {
  struct stat s;
  return !lstat(OWNER "direct", &s) && S_ISREG(s.st_mode) && s.st_uid == 0 &&
         !(s.st_mode & 022) && lstat(OWNER "cluster", &s) < 0 &&
         errno == ENOENT;
}
#ifdef VOTER_ADMISSION_BARRIER
/* Lock across the final admission decision and all binds, not while waiting
 * for a permit. Keep clear of the socket activation FD range [3,3+COUNT).
 * CLOEXEC releases only after sockets belong to the controller image. */
static void enter_admission_barrier(void) {
  int low = open(OWNER "admission.lock", O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
  struct stat s;
  if (low < 0 || fstat(low, &s) || !S_ISREG(s.st_mode) || s.st_uid != 0 ||
      (s.st_mode & 0777) != 0444 || s.st_nlink != 1)
    fail("admission lock identity");
  int fd = fcntl(low, F_DUPFD_CLOEXEC, 3 + COUNT);
  if (fd < 0)
    fail("admission lock descriptor");
  close(low);
  if (flock(fd, LOCK_SH) || !admitted())
    fail("admission revoked before bind");
}
#endif
#ifdef VOTER_LIFETIME_OWNER
#ifndef VOTER_ADMISSION_BARRIER
#error "a lifetime owner also requires a commissioned admission barrier"
#endif
static void take_owner(void) {
  int fd = open(OWNER "serving.lock", O_RDONLY | O_NONBLOCK | O_NOFOLLOW);
  struct stat st;
  if (fd < 0 || fstat(fd, &st) || st.st_mode != (S_IFREG | 0444) ||
      st.st_uid != 0 || st.st_nlink != 1 || flock(fd, LOCK_EX | LOCK_NB))
    fail("exclusive lifetime owner");
  // Outside the inherited socket range. Deliberately survive exec.
  if (fcntl(fd, F_DUPFD, 64) < 0) fail("inherit lifetime owner");
  close(fd);
}
#endif
int main(int argc, char **argv) {
  int fds[COUNT];
  char names[192] = {0}, pid[32], count[16], flags[COUNT][120];
  char *args[COUNT + 5] = {BINARY, "--global.checknewversion=false",
                           "--global.sendanonymoususage=false",
                           "--providers.file.directory=/entry"};
  if (geteuid() != 0 || prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) < 0)
    fail("bootstrap identity");
  for (int i = 0; i < COUNT; i++) {
    const struct endpoint *e = &endpoints[i];
    if (i) {
      strcat(names, ":");
    }
    strcat(names, e->name);
    snprintf(flags[i], sizeof flags[i], "--entrypoints.%s.address=%s:%d/%s",
             e->name, e->ip, e->port, e->type == SOCK_STREAM ? "tcp" : "udp");
    args[i + 4] = flags[i];
  }
  if (argc != COUNT + 4)
    fail("unexpected controller argument count");
  for (int i = 1; i < argc; i++) {
    int matches = 0;
    for (int j = 1; j < argc; j++)
      matches += !strcmp(argv[j], args[i]);
    if (matches != 1)
      fail("unexpected controller arguments");
  }
  while (!admitted())
    usleep(100000);
#ifdef VOTER_ADMISSION_BARRIER
  enter_admission_barrier();
#ifdef VOTER_LIFETIME_OWNER
  take_owner();
#endif
#endif
  for (int i = 0; i < COUNT; i++) {
    const struct endpoint *e = &endpoints[i];
    struct sockaddr_in a = {.sin_family = AF_INET, .sin_port = htons(e->port)};
    if (inet_pton(AF_INET, e->ip, &a.sin_addr) != 1)
      fail("address");
    int fd = socket(AF_INET, e->type | SOCK_CLOEXEC, 0), one = 1;
    if (fd < 0 ||
        (e->type == SOCK_STREAM &&
         setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one) < 0) ||
        bind(fd, (struct sockaddr *)&a, sizeof a) < 0 ||
        (e->type == SOCK_STREAM && listen(fd, SOMAXCONN) < 0))
      fail("direct socket");
    fds[i] = fcntl(fd, F_DUPFD_CLOEXEC, 32);
    if (fds[i] < 0)
      fail("duplicate");
    close(fd);
  }
  for (int i = 0; i < COUNT; i++) {
    if (dup3(fds[i], 3 + i, 0) < 0)
      fail("inherit");
    close(fds[i]);
  }
  snprintf(pid, sizeof pid, "%ld", (long)getpid());
  snprintf(count, sizeof count, "%d", COUNT);
  if (clearenv() || setenv("HOME", "/tmp", 1))
    fail("controller environment");
  if (setenv("LISTEN_PID", pid, 1) || setenv("LISTEN_FDS", count, 1) ||
      setenv("LISTEN_FDNAMES", names, 1))
    fail("activation environment");
  if (!admitted())
    fail("permit withdrawn");
  if (setgroups(0, NULL) < 0 || setresgid(65532, 65532, 65532) < 0 ||
      setresuid(65532, 65532, 65532) < 0)
    fail("drop identity");
  struct __user_cap_header_struct h = {.version = _LINUX_CAPABILITY_VERSION_3,
                                       .pid = 0};
  struct __user_cap_data_struct caps[2] = {{0}};
  if (syscall(SYS_capset, &h, caps) < 0 || syscall(SYS_capget, &h, caps) < 0 ||
      getuid() != 65532 || geteuid() != 65532 || getgid() != 65532 ||
      getegid() != 65532 || getgroups(0, NULL) != 0 ||
      prctl(PR_GET_NO_NEW_PRIVS, 0, 0, 0, 0) != 1)
    fail("verify identity");
  for (int i = 0; i < 2; i++)
    if (caps[i].effective || caps[i].permitted || caps[i].inheritable)
      fail("capabilities retained");
  if (!admitted())
    fail("permit lost after dropping privileges");
  execv(BINARY, args);
  fail("exec pinned controller");
}
