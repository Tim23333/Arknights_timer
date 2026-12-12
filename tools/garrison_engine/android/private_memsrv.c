/* The general v5 service remains unchanged. This entry point owns the
 * authenticated, ADB-only Unix socket for one garrison engine session. */
#define _GNU_SOURCE
#define main memsrv_v5
#include "../../../core/emulator/enemy_health/memsrv.c"
#undef main

#include <limits.h>
#include <poll.h>
#include <stddef.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>

#define KEY_SIZE 32
#define LEASE_MS 15000
#define AUTH_MS 1500
#ifndef GARRISON_SOCKET_ROOT
#define GARRISON_SOCKET_ROOT "/data/local/.timeline-garrison"
#endif

static volatile sig_atomic_t closing;

static void stop_listener(int signum) {
    (void)signum;
    closing = 1;
}

static int64_t now_ms(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) return -1;
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int read_before(int fd, void *data, size_t length, int64_t deadline) {
    unsigned char *out = data;
    while (length && !closing) {
        int64_t remaining = deadline - now_ms();
        if (remaining <= 0 || remaining > INT_MAX) return -1;
        struct pollfd item = {.fd = fd, .events = POLLIN};
        int result = poll(&item, 1, (int)remaining);
        if (result < 0 && errno == EINTR) continue;
        if (result <= 0) return -1;
        ssize_t received = read(fd, out, length);
        if (received <= 0) return -1;
        out += received;
        length -= (size_t)received;
    }
    return length ? -1 : 0;
}

static unsigned long long positive_number(const char *value) {
    char *end;
    errno = 0;
    if (*value < '1' || *value > '9') return 0;
    unsigned long long number = strtoull(value, &end, 10);
    return errno || *end ? 0 : number;
}

static int verified_boot(const char *expected) {
    if (strlen(expected) != 36) return 0;
    int file = open("/proc/sys/kernel/random/boot_id", O_RDONLY | O_CLOEXEC);
    if (file < 0) return 0;
    char observed[38];
    ssize_t count = read(file, observed, sizeof(observed));
    close(file);
    return count >= 36 && !memcmp(observed, expected, 36);
}

static int open_verified_process(const char *pid, unsigned long long expected) {
    char path[64];
    snprintf(path, sizeof(path), "/proc/%s", pid);
    int directory = open(path, O_DIRECTORY | O_RDONLY | O_CLOEXEC);
    if (directory < 0) return -1;
    int stat = openat(directory, "stat", O_RDONLY | O_CLOEXEC);
    char raw[4096];
    ssize_t size = stat < 0 ? -1 : read(stat, raw, sizeof(raw) - 1);
    if (stat >= 0) close(stat);
    if (size > 0) {
        raw[size] = '\0';
        char *cursor = strrchr(raw, ')');
        if (cursor) {
            cursor += 2;
            char *state = NULL;
            for (int field = 3; field <= 22 && cursor; field++) {
                char *item = strtok_r(cursor, " ", &state);
                if (!item) break;
                if (field == 22 && positive_number(item) == expected) return directory;
                cursor = state;
            }
        }
    }
    close(directory);
    return -1;
}

static int private_listener(const char *path) {
    struct sockaddr_un addr = {.sun_family = AF_UNIX};
    if (strlen(path) >= sizeof(addr.sun_path)) return -1;
    strcpy(addr.sun_path, path);
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) ||
        chmod(path, S_IRUSR | S_IWUSR) || listen(fd, 2)) {
        close(fd);
        return -1;
    }
    return fd;
}

static int authenticate(int fd, const unsigned char expected[KEY_SIZE]) {
    unsigned char key[KEY_SIZE];
    if (read_before(fd, key, sizeof(key), now_ms() + AUTH_MS)) return -1;
    volatile unsigned int mismatch = 0;
    for (size_t i = 0; i < sizeof(key); i++) mismatch |= key[i] ^ expected[i];
    return mismatch ? -1 : 0;
}

static int hex_digit(unsigned char value) {
    if (value >= '0' && value <= '9') return value - '0';
    if (value >= 'a' && value <= 'f') return value - 'a' + 10;
    return -1;
}

static int read_session_key(unsigned char key[KEY_SIZE]) {
    unsigned char text[KEY_SIZE * 2];
    /* The shell subprocess may handle its stdin as text on Windows. */
    if (read_before(STDIN_FILENO, text, sizeof(text), now_ms() + LEASE_MS)) return -1;
    for (size_t index = 0; index < KEY_SIZE; index++) {
        int high = hex_digit(text[2 * index]);
        int low = hex_digit(text[2 * index + 1]);
        if (high < 0 || low < 0) return -1;
        key[index] = (unsigned char)(high * 16 + low);
    }
    return 0;
}

static void serve_client(int client, int listener, pid_t owner, int target,
                         const unsigned char key[KEY_SIZE]) {
    close(listener);
    if (prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() != owner) _exit(5);
    if (authenticate(client, key)) _exit(6);
    if (dup2(client, STDIN_FILENO) < 0 || dup2(client, STDOUT_FILENO) < 0) _exit(7);
    close(client);
    /* An open /proc directory refers to the original process even if its PID is reused. */
    char pinned[32];
    snprintf(pinned, sizeof(pinned), "self/fd/%d", target);
    char *v5_args[] = {"garrison-memsrv", pinned, NULL};
    _exit(memsrv_v5(2, v5_args));
}

static void supervise(int listener, int target, const unsigned char key[KEY_SIZE]) {
    pid_t worker = 0;
    int64_t deadline = now_ms() + LEASE_MS;
    while (!closing) {
        if (worker) {
            pid_t stopped = waitpid(worker, NULL, WNOHANG);
            if (stopped == worker || (stopped < 0 && errno == ECHILD)) worker = 0;
        }
        if (now_ms() >= deadline) break;
        struct pollfd items[] = {
            {.fd = STDIN_FILENO, .events = POLLIN},
            {.fd = worker ? -1 : listener, .events = POLLIN},
        };
        int ready = poll(items, 2, worker ? 40 : 250);
        if (ready < 0 && errno != EINTR) break;
        if (ready <= 0 || closing) continue;
        if (items[0].revents) {
            char signals[32];
            ssize_t size = read(STDIN_FILENO, signals, sizeof(signals));
            if (size <= 0) break;
            int valid = 1;
            for (ssize_t index = 0; index < size; index++) valid &= signals[index] == '+';
            if (!valid) break;
            deadline = now_ms() + LEASE_MS;
        }
        if (items[1].revents & POLLIN) {
            int client = accept4(listener, NULL, NULL, SOCK_CLOEXEC);
            if (client < 0) continue;
            pid_t owner = getpid();
            pid_t child = fork();
            if (!child) serve_client(client, listener, owner, target, key);
            close(client);
            if (child > 0) worker = child;
        }
    }
    if (worker) {
        kill(worker, SIGKILL);
        while (waitpid(worker, NULL, 0) < 0 && errno == EINTR) {}
    }
}

int main(int argc, char **argv) {
    if (argc != 4 || positive_number(argv[1]) == 0 || positive_number(argv[1]) > INT_MAX ||
        !verified_boot(argv[3])) return 2;
    unsigned long long expected = positive_number(argv[2]);
    if (!expected) return 2;
    int target = open_verified_process(argv[1], expected);
    if (target < 0) return 3;
    struct sigaction handler = {.sa_handler = stop_listener};
    sigemptyset(&handler.sa_mask);
    sigaction(SIGTERM, &handler, NULL);
    sigaction(SIGHUP, &handler, NULL);
    sigaction(SIGINT, &handler, NULL);
    signal(SIGCHLD, SIG_DFL);
    signal(SIGPIPE, SIG_IGN);
    unsigned char key[KEY_SIZE];
    if (read_session_key(key)) return 4;

    umask(077);
    char directory[] = GARRISON_SOCKET_ROOT "/.timeline-garrison-XXXXXX";
    if (!mkdtemp(directory)) return 8;
    char path[sizeof(directory) + sizeof("/socket")];
    snprintf(path, sizeof(path), "%s/socket", directory);
    int listener = private_listener(path);
    if (listener >= 0) {
        if (dprintf(STDOUT_FILENO, "READY %s\n", path) >= 0) supervise(listener, target, key);
        close(listener);
    }
    int socket_removed = !unlink(path) || errno == ENOENT;
    int directory_removed = !rmdir(directory) || errno == ENOENT;
    close(target);
    if (listener < 0) return 9;
    if (!socket_removed || !directory_removed) return 10;
    (void)write_exact(STDOUT_FILENO, "CLOSED\n", 7);
    return 0;
}
