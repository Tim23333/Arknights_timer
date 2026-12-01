/*
 * private_sniff — Timeline 内置抓包器（B 方案，Android，需 root）
 *
 * 只做一件事：在 AF_PACKET 上抓 TCP，把原始以太网/回环帧写成 pcap 到 stdout，
 * 由宿主端的 garrison_packets.PcapReader 解码。宿主命令形如：
 *
 *   sniff -w - --pair 10.0.0.2:41000-203.0.113.9:6101 [...]
 *   sniff -w - --opening 10.0.0.2 --port 6101
 *
 * 语义刻意保持窄：仅 IPv4/IPv6 TCP，仅匹配命令行给出的地址端口对；
 * 不解析更高层协议、不落盘、不重排。与 tcpdump 的 `-w -` 输出兼容（pcap 头 + 记录）。
 *
 * 构建（任选其一，产物命名 private-sniff-{arm64,x86_64}）：
 *   ziglang cc -target aarch64-linux-musl -static -O2 -o private-sniff-arm64 private_sniff.c
 *   $NDK/toolchains/llvm/prebuilt/windows-x86_64/bin/aarch64-linux-android26-clang -static -O2 ...
 *
 * 许可：本文件为本仓库原创，随仓库许可证发布；不含 libpcap。
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <linux/if_ether.h>
#include <linux/if_packet.h>
#include <net/if.h>
#include <netinet/in.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

#define MAX_PAIRS 8
#define SNAP_LEN 65535
#define PCAP_MAGIC 0xa1b2c3d4u

struct pair { uint32_t a, b; uint16_t pa, pb; };

static volatile sig_atomic_t stopping = 0;

static void on_signal(int sig) { (void)sig; stopping = 1; }

static int write_output(const void *data, size_t length) {
    const unsigned char *next = data;
    while (length) {
        ssize_t written = write(STDOUT_FILENO, next, length);
        if (written < 0 && errno == EINTR && !stopping) continue;
        if (written <= 0) return 0;
        next += written;
        length -= (size_t)written;
    }
    return 1;
}

static int write_pcap_header(void) {
    struct {
        uint32_t magic; uint16_t major, minor; int32_t zone; uint32_t sigfigs, snaplen, network;
    } header = {PCAP_MAGIC, 2, 4, 0, 0, SNAP_LEN, 1 /* LINKTYPE_ETHERNET */};
    return write_output(&header, sizeof header);
}

static uint32_t parse_address(const char *text, int *ok) {
    struct in_addr v4;
    if (inet_pton(AF_INET, text, &v4) == 1) { *ok = 1; return v4.s_addr; }
    *ok = 0;
    return 0;
}

static int parse_pair(const char *text, struct pair *out) {
    char copy[128];
    snprintf(copy, sizeof copy, "%s", text);
    char *dash = strchr(copy, '-');
    if (!dash) return 0;
    *dash = '\0';
    char *first = copy, *second = dash + 1;
    char *colon = strrchr(first, ':');
    if (!colon) return 0;
    *colon = '\0';
    long pa = strtol(colon + 1, NULL, 10);
    colon = strrchr(second, ':');
    if (!colon) return 0;
    *colon = '\0';
    long pb = strtol(colon + 1, NULL, 10);
    if (pa <= 0 || pa > 65535 || pb <= 0 || pb > 65535) return 0;
    int ok = 0;
    out->a = parse_address(first, &ok);
    if (!ok) return 0;
    out->b = parse_address(second, &ok);
    if (!ok) return 0;
    out->pa = (uint16_t)pa;
    out->pb = (uint16_t)pb;
    return 1;
}

static int tcp_packet(const unsigned char *frame, ssize_t len) {
    if (len < (ssize_t)(ETH_HLEN + 20)) return 0;
    uint16_t ether = (uint16_t)((frame[12] << 8) | frame[13]);
    ssize_t offset = ETH_HLEN;
    if (ether == ETH_P_8021Q) { offset += 4; }
    if (len < offset + 20) return 0;
    const unsigned char *ip = frame + offset;
    if ((ip[0] >> 4) != 4 || ip[9] != IPPROTO_TCP) return 0;
    uint16_t frag = (uint16_t)((ip[6] << 8) | ip[7]);
    if ((frag & 0x1fff) != 0) return 0;          /* 不拼分片，抓头片足够 */
    uint32_t header = (uint32_t)(ip[0] & 0x0f) * 4;
    if (header < 20) return 0;
    return (int)(ip - frame) + (int)header + 20 <= len;   /* 至少含 TCP 头 */
}

static int matches(const unsigned char *frame, const struct pair *pairs, int count,
                   uint32_t opening, uint16_t opening_port) {
    ssize_t offset = ETH_HLEN;
    if ((uint16_t)((frame[12] << 8) | frame[13]) == ETH_P_8021Q) offset += 4;
    const unsigned char *ip = frame + offset;
    uint32_t src, dst;
    memcpy(&src, ip + 12, 4);
    memcpy(&dst, ip + 16, 4);
    uint32_t header = (uint32_t)(ip[0] & 0x0f) * 4;
    const unsigned char *tcp = ip + header;
    uint16_t sport = (uint16_t)((tcp[0] << 8) | tcp[1]);
    uint16_t dport = (uint16_t)((tcp[2] << 8) | tcp[3]);
    for (int i = 0; i < count; i++) {
        const struct pair *p = &pairs[i];
        if ((src == p->a && dst == p->b && sport == p->pa && dport == p->pb) ||
            (src == p->b && dst == p->a && sport == p->pb && dport == p->pa)) return 1;
    }
    if (opening != 0) {
        if (src == opening && dport == opening_port) return 1;
        if (dst == opening && sport == opening_port) return 1;
    }
    return 0;
}

int main(int argc, char **argv) {
    struct pair pairs[MAX_PAIRS];
    int count = 0;
    uint32_t opening = 0;
    uint16_t opening_port = 0;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "-w") && i + 1 < argc) { i++; continue; }  /* 输出恒为 stdout */
        if (!strcmp(argv[i], "--pair") && i + 1 < argc) {
            if (count < MAX_PAIRS && parse_pair(argv[i + 1], &pairs[count])) count++;
            else { fprintf(stderr, "sniff: bad --pair %s\n", argv[i + 1]); return 2; }
            i++; continue;
        }
        if (!strcmp(argv[i], "--opening") && i + 1 < argc) {
            int ok = 0;
            opening = parse_address(argv[i + 1], &ok);
            if (!ok) { fprintf(stderr, "sniff: bad --opening\n"); return 2; }
            i++; continue;
        }
        if (!strcmp(argv[i], "--port") && i + 1 < argc) {
            opening_port = (uint16_t)strtol(argv[i + 1], NULL, 10);
            i++; continue;
        }
        if (!strcmp(argv[i], "-h") || !strcmp(argv[i], "--help")) {
            fprintf(stderr, "usage: sniff -w - (--pair a:p-b:p | --opening addr --port N)\n");
            return 0;
        }
    }
    if (!count && !opening) { fprintf(stderr, "sniff: no filter\n"); return 2; }

    struct sigaction action;
    memset(&action, 0, sizeof action);
    action.sa_handler = on_signal;           /* 不设 SA_RESTART：recv 必须被打断才能退出 */
    sigemptyset(&action.sa_mask);
    sigaction(SIGTERM, &action, NULL);
    sigaction(SIGINT, &action, NULL);

    int fd = socket(AF_PACKET, SOCK_RAW, htons(ETH_P_ALL));
    if (fd < 0) { perror("sniff: socket"); return 1; }
    struct sockaddr_ll bind_addr = {0};
    bind_addr.sll_family = AF_PACKET;
    bind_addr.sll_protocol = htons(ETH_P_ALL);
    bind_addr.sll_ifindex = 0;  /* AF_PACKET 无 "any"；0 表示接收所有接口 */
    if (bind(fd, (struct sockaddr *)&bind_addr, sizeof bind_addr) < 0) {
        perror("sniff: bind"); close(fd); return 1;
    }

    int failed = !write_pcap_header();
    static unsigned char buffer[SNAP_LEN];
    while (!stopping && !failed) {
        ssize_t len = recv(fd, buffer, sizeof buffer, 0);
        if (len < 0) {
            if (errno == EINTR) continue;
            perror("sniff: recv");
            close(fd);
            return 1;
        }
        if (len == 0) {
            break;
        }
        if (!tcp_packet(buffer, len) || !matches(buffer, pairs, count, opening, opening_port)) continue;
        struct timeval now;
        gettimeofday(&now, NULL);
        struct { uint32_t sec, usec, incl, orig; } record = {
            (uint32_t)now.tv_sec, (uint32_t)now.tv_usec, (uint32_t)len, (uint32_t)len};
        failed = !write_output(&record, sizeof record) || !write_output(buffer, (size_t)len);
    }
    close(fd);
    if (failed && !stopping) {
        fprintf(stderr, "sniff: output stream failed\n");
        return 1;
    }
    return 0;
}
