#ifndef __WAKE_PIPE_H__
#define __WAKE_PIPE_H__

/*
 * Process-local self-pipe. Signal handlers set their flag and then notify the
 * pipe, so a signal delivered just before the process blocks still wakes it up.
 */

/**
 * Create this process's pipe, replacing one inherited across fork().
 * @return read end to monitor for readability, or -1 on error (errno set)
 */
int wake_pipe_open(void);

/* Wake the process. Async-signal-safe; does nothing when no pipe is open. */
void wake_pipe_notify(void);

/* Discard pending notifications. */
void wake_pipe_drain(void);

/* Close both ends, e.g. in a child that must not wake its parent. */
void wake_pipe_close(void);

#endif /* __WAKE_PIPE_H__ */
