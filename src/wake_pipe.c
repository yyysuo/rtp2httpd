#include "wake_pipe.h"
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <unistd.h>

static int wake_read_fd = -1;
static volatile sig_atomic_t wake_write_fd = -1;

static int wake_pipe_prepare_fd(int fd) {
  int flags = fcntl(fd, F_GETFL, 0);
  if (flags < 0 || fcntl(fd, F_SETFL, flags | O_NONBLOCK) < 0)
    return -1;
  return fcntl(fd, F_SETFD, FD_CLOEXEC);
}

int wake_pipe_open(void) {
  int fds[2];

  if (pipe(fds) < 0)
    return -1;
  if (wake_pipe_prepare_fd(fds[0]) < 0 || wake_pipe_prepare_fd(fds[1]) < 0) {
    int saved_errno = errno;
    close(fds[0]);
    close(fds[1]);
    errno = saved_errno;
    return -1;
  }

  wake_pipe_close();
  wake_read_fd = fds[0];
  wake_write_fd = fds[1];
  return wake_read_fd;
}

void wake_pipe_notify(void) {
  int fd = (int)wake_write_fd;
  int saved_errno = errno;

  if (fd >= 0) {
    /* A full pipe already guarantees a wakeup. */
    ssize_t written = write(fd, "", 1);
    (void)written;
  }
  errno = saved_errno;
}

void wake_pipe_drain(void) {
  char buffer[64];
  ssize_t bytes;

  do {
    bytes = read(wake_read_fd, buffer, sizeof(buffer));
  } while (bytes > 0 || (bytes < 0 && errno == EINTR));
}

void wake_pipe_close(void) {
  int write_fd = (int)wake_write_fd;

  /* Hide the descriptor from signal handlers before it can be reused. */
  wake_write_fd = -1;
  if (write_fd >= 0)
    close(write_fd);
  if (wake_read_fd >= 0)
    close(wake_read_fd);
  wake_read_fd = -1;
}
