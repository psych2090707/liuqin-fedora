/* SPDX-License-Identifier: MIT */
/*
 * liuqin-recovery-daemon: Standalone native Recovery boot switcher & BCB guard
 * for Xiaomi Pad 6 Pro (liuqin) Route 3 dual boot (HyperOS + Fedora).
 *
 * Implements the Unix socket JSON-over-newline RPC protocol consumed by
 * liuqin-recovery-ui (LVGL 9.6.0). All block devices are sealed read-only
 * via BLKROSET at startup; only boot_a + linux_boot (during confirmed switch)
 * or misc (during clean boot-recovery BCB exit) are momentarily unsealed,
 * written with full readback verification and rollback, then re-sealed.
 */
#define _GNU_SOURCE
#include "cJSON.h"
#include "sha256.h"

#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/fs.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define DEFAULT_SOCKET_PATH "/run/liuqin-recovery-ui.sock"
#define STORE_MOUNT_POINT   "/mnt/linux_boot"
#define LOG_FILE_PATH       "/run/liuqin-recovery.log"
#define MAX_REQ_BYTES       4096
#define TOKEN_TTL_SEC       60
#define MIN_BATTERY_PCT     30
#define BCB_BYTES           2048
#define BCB_CMD_BYTES       32
#define SECTOR_BYTES        4096
#define IO_CHUNK_BYTES      (1024 * 1024)

typedef struct {
    char root_dir[256];
    char socket_path[512];
    char store_dir[512];     /* non-empty in test mode (skip mount) */
    char boot_a_path[512];   /* override in test mode */
    char misc_path[512];     /* override in test mode */
    char power_bin[512];     /* /usr/sbin/liuqin-ui-power */
    bool test_mode;
    bool inject_readback_fail;
    int min_battery_pct;
} config_t;

typedef struct {
    bool valid;
    char kind[32];      /* "switch" or "exit" */
    char token[65];
    char boot_id[64];
    char system_id[64];
    char target_name[128];
    char target_image[256];
    char target_type[32];
    char target_sha256[65];
    uint64_t target_bytes;
    char exit_action[32];
    time_t expires_at;
} pending_confirm_t;

typedef struct {
    bool captured;
    bool is_consumed_recovery;
    uint8_t initial_bcb[BCB_BYTES];
    char bcb_sha256[65];
} bcb_state_t;

typedef struct {
    char name[64];
    char node[32];
    char parent[32];
    uint64_t bytes;
    bool readonly;
} part_info_t;

static config_t g_cfg;
static pending_confirm_t g_pending;
static bcb_state_t g_bcb;
static volatile sig_atomic_t g_stop = 0;
static bool g_write_failed = false;
static char g_last_boot_id[64];
static char g_serial[64] = "UNKNOWN";
static char g_slot[16] = "a";
static bool g_unlocked = false;
static char g_kernel[128] = "unknown";
static char g_build_id[128] = "local-dev";
static int g_fixed_installer = 0;

static void handle_sig(int sig) {
    (void)sig;
    g_stop = 1;
}

static time_t mono_now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec;
}

static void log_msg(const char *fmt, ...) {
    va_list ap;
    char buf[1024];
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    fprintf(stderr, "[recovery-daemon] %s\n", buf);
    fflush(stderr);
    if (!g_cfg.test_mode) {
        FILE *f = fopen(LOG_FILE_PATH, "a");
        if (f) {
            fprintf(f, "[%lld] %s\n", (long long)mono_now(), buf);
            fclose(f);
        }
    }
}

static void join_root(char *out, size_t cap, const char *rel) {
    if (strcmp(g_cfg.root_dir, "/") == 0) {
        snprintf(out, cap, "/%s", rel[0] == '/' ? rel + 1 : rel);
    } else {
        snprintf(out, cap, "%s/%s", g_cfg.root_dir, rel[0] == '/' ? rel + 1 : rel);
    }
}

static bool read_text_file(const char *path, char *buf, size_t cap) {
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return false;
    ssize_t n = read(fd, buf, cap - 1);
    close(fd);
    if (n < 0) return false;
    buf[n] = '\0';
    while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r')) buf[--n] = '\0';
    return true;
}

static bool write_all(int fd, const void *buf, size_t len) {
    const uint8_t *p = (const uint8_t *)buf;
    size_t off = 0;
    while (off < len) {
        ssize_t n = write(fd, p + off, len - off);
        if (n < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        off += (size_t)n;
    }
    return true;
}

static bool pread_all(int fd, void *buf, size_t len, off_t offset) {
    uint8_t *p = (uint8_t *)buf;
    size_t off = 0;
    while (off < len) {
        ssize_t n = pread(fd, p + off, len - off, offset + (off_t)off);
        if (n < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        if (n == 0) return false;
        off += (size_t)n;
    }
    return true;
}

static bool pwrite_all(int fd, const void *buf, size_t len, off_t offset) {
    const uint8_t *p = (const uint8_t *)buf;
    size_t off = 0;
    while (off < len) {
        ssize_t n = pwrite(fd, p + off, len - off, offset + (off_t)off);
        if (n < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        off += (size_t)n;
    }
    return true;
}

static bool gen_random_hex(char out[65], size_t bytes) {
    uint8_t raw[32];
    if (bytes > 32) bytes = 32;
    size_t got = 0;
    while (got < bytes) {
        ssize_t n = getrandom(raw + got, bytes - got, 0);
        if (n < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        got += (size_t)n;
    }
    static const char digits[] = "0123456789abcdef";
    for (size_t i = 0; i < bytes; ++i) {
        out[i * 2] = digits[(raw[i] >> 4) & 0xf];
        out[i * 2 + 1] = digits[raw[i] & 0xf];
    }
    out[bytes * 2] = '\0';
    return true;
}

static bool valid_sha256_hex(const char *s) {
    if (!s || strlen(s) != 64) return false;
    for (int i = 0; i < 64; ++i) {
        if (!((s[i] >= '0' && s[i] <= '9') || (s[i] >= 'a' && s[i] <= 'f'))) return false;
    }
    return true;
}

static bool valid_rel_image_path(const char *s) {
    if (!s || !s[0] || s[0] == '/' || strstr(s, "..")) return false;
    if (strncmp(s, "systems/", 8) != 0) return false;
    for (const char *p = s; *p; ++p) {
        if (!isalnum((unsigned char)*p) && *p != '/' && *p != '-' && *p != '_' && *p != '.') return false;
    }
    return true;
}

static bool parse_cmdline_kv(const char *cmdline, const char *key, char *out, size_t cap) {
    size_t klen = strlen(key);
    const char *p = cmdline;
    while (*p) {
        while (*p == ' ' || *p == '\t') p++;
        if (!*p) break;
        const char *end = p;
        while (*end && *end != ' ' && *end != '\t') end++;
        if ((size_t)(end - p) > klen + 1 && strncmp(p, key, klen) == 0 && p[klen] == '=') {
            size_t vlen = (size_t)(end - p) - klen - 1;
            if (vlen >= cap) vlen = cap - 1;
            memcpy(out, p + klen + 1, vlen);
            out[vlen] = '\0';
            return true;
        }
        p = end;
    }
    return false;
}

static void load_device_identity(void) {
    char path[512], buf[4096];

    join_root(path, sizeof(path), "proc/sys/kernel/random/boot_id");
    if (!read_text_file(path, g_last_boot_id, sizeof(g_last_boot_id))) {
        snprintf(g_last_boot_id, sizeof(g_last_boot_id), "00000000-0000-0000-0000-000000000000");
    }

    join_root(path, sizeof(path), "proc/cmdline");
    if (read_text_file(path, buf, sizeof(buf))) {
        char val[128];
        if (parse_cmdline_kv(buf, "androidboot.serialno", val, sizeof(val))) {
            snprintf(g_serial, sizeof(g_serial), "%.63s", val);
        }
        if (parse_cmdline_kv(buf, "androidboot.slot_suffix", val, sizeof(val))) {
            if (val[0] == '_') snprintf(g_slot, sizeof(g_slot), "%.15s", val + 1);
            else snprintf(g_slot, sizeof(g_slot), "%.15s", val);
        }
        if (parse_cmdline_kv(buf, "androidboot.verifiedbootstate", val, sizeof(val))) {
            g_unlocked = (strcmp(val, "orange") == 0);
        }
    }

    join_root(path, sizeof(path), "proc/sys/kernel/osrelease");
    read_text_file(path, g_kernel, sizeof(g_kernel));

    join_root(path, sizeof(path), "etc/liuqin-native-recovery.json");
    if (read_text_file(path, buf, sizeof(buf))) {
        cJSON *m = cJSON_Parse(buf);
        if (m) {
            cJSON *bid = cJSON_GetObjectItemCaseSensitive(m, "build_id");
            if (cJSON_IsString(bid)) snprintf(g_build_id, sizeof(g_build_id), "%s", bid->valuestring);
            cJSON *fi = cJSON_GetObjectItemCaseSensitive(m, "fixed_installer_version");
            if (cJSON_IsNumber(fi) && (int)fi->valuedouble == 1) g_fixed_installer = 1;
            cJSON_Delete(m);
        }
    }
}

static int read_battery_pct(void) {
    char path[512], buf[64];
    join_root(path, sizeof(path), "sys/class/power_supply/qcom-battmgr-bat/capacity");
    if (!read_text_file(path, buf, sizeof(buf))) {
        join_root(path, sizeof(path), "sys/class/power_supply/battery/capacity");
        if (!read_text_file(path, buf, sizeof(buf))) return -1;
    }
    char *end = NULL;
    long v = strtol(buf, &end, 10);
    if (end == buf || *end != '\0' || v < 0 || v > 100) return -1;
    return (int)v;
}

static size_t list_partitions(part_info_t *out, size_t max_out) {
    char dirpath[512];
    join_root(dirpath, sizeof(dirpath), "sys/class/block");
    DIR *d = opendir(dirpath);
    if (!d) return 0;
    size_t count = 0;
    struct dirent *de;
    while ((de = readdir(d)) != NULL && count < max_out) {
        if (strncmp(de->d_name, "sd", 2) != 0) continue;
        /* Skip whole disks (no digit suffix) for partition listing */
        size_t nl = strlen(de->d_name);
        if (nl < 4 || nl >= sizeof(out[0].node) || !isdigit((unsigned char)de->d_name[nl - 1])) continue;

        char uevent_path[1024], buf[2048];
        snprintf(uevent_path, sizeof(uevent_path), "%s/%s/uevent", dirpath, de->d_name);
        if (!read_text_file(uevent_path, buf, sizeof(buf))) continue;

        char partname[64] = {0};
        char *line = buf;
        while (line && *line) {
            char *next = strchr(line, '\n');
            if (next) *next++ = '\0';
            if (strncmp(line, "PARTNAME=", 9) == 0) {
                snprintf(partname, sizeof(partname), "%s", line + 9);
                break;
            }
            line = next;
        }
        if (!partname[0]) continue;

        part_info_t *pi = &out[count];
        memset(pi, 0, sizeof(*pi));
        snprintf(pi->name, sizeof(pi->name), "%s", partname);
        snprintf(pi->node, sizeof(pi->node), "%.31s", de->d_name);
        /* Parent disk name: strip trailing digits */
        size_t pl = nl;
        while (pl > 0 && isdigit((unsigned char)de->d_name[pl - 1])) pl--;
        if (pl >= sizeof(pi->parent)) pl = sizeof(pi->parent) - 1;
        memcpy(pi->parent, de->d_name, pl);
        pi->parent[pl] = '\0';

        char size_path[1024], ro_path[1024], numbuf[64];
        snprintf(size_path, sizeof(size_path), "%s/%s/size", dirpath, de->d_name);
        if (read_text_file(size_path, numbuf, sizeof(numbuf))) {
            pi->bytes = strtoull(numbuf, NULL, 10) * 512ULL;
        }
        snprintf(ro_path, sizeof(ro_path), "%s/%s/ro", dirpath, de->d_name);
        if (read_text_file(ro_path, numbuf, sizeof(numbuf))) {
            pi->readonly = (strcmp(numbuf, "1") == 0);
        }
        count++;
    }
    closedir(d);
    return count;
}

static bool find_partition(const char *partname, part_info_t *out) {
    part_info_t parts[256];
    size_t n = list_partitions(parts, 256);
    for (size_t i = 0; i < n; ++i) {
        if (strcmp(parts[i].name, partname) == 0) {
            *out = parts[i];
            return true;
        }
    }
    return false;
}

static bool set_blk_ro(const char *devpath, int ro_val) {
    if (g_cfg.test_mode) return true;
    int fd = open(devpath, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return false;
    int rc = ioctl(fd, BLKROSET, &ro_val);
    close(fd);
    return rc == 0;
}

static bool seal_all_storage(void) {
    if (g_cfg.test_mode) return true;
    DIR *d = opendir("/sys/class/block");
    if (!d) return false;
    bool all_ok = true;
    struct dirent *de;
    while ((de = readdir(d)) != NULL) {
        if (strncmp(de->d_name, "sd", 2) != 0) continue;
        char devpath[320];
        snprintf(devpath, sizeof(devpath), "/dev/%s", de->d_name);
        if (access(devpath, F_OK) == 0) {
            if (!set_blk_ro(devpath, 1)) all_ok = false;
        }
    }
    closedir(d);
    return all_ok;
}

static bool all_storage_sealed(void) {
    if (g_cfg.test_mode) return true;
    part_info_t parts[256];
    size_t n = list_partitions(parts, 256);
    if (n == 0) return false;
    for (size_t i = 0; i < n; ++i) {
        if (!parts[i].readonly) return false;
    }
    return true;
}

static bool get_partition_devpath(const char *partname, char *out, size_t cap, uint64_t *size_out, char *parent_dev, size_t pcap) {
    if (g_cfg.test_mode) {
        const char *override = NULL;
        if (strcmp(partname, "boot_a") == 0 && g_cfg.boot_a_path[0]) override = g_cfg.boot_a_path;
        else if (strcmp(partname, "misc") == 0 && g_cfg.misc_path[0]) override = g_cfg.misc_path;
        if (!override) return false;
        struct stat st;
        if (stat(override, &st) != 0) return false;
        snprintf(out, cap, "%s", override);
        if (size_out) *size_out = (uint64_t)st.st_size;
        if (parent_dev && pcap > 0) parent_dev[0] = '\0';
        return true;
    }
    part_info_t pi;
    if (!find_partition(partname, &pi)) return false;
    snprintf(out, cap, "/dev/%s", pi.node);
    if (size_out) *size_out = pi.bytes;
    if (parent_dev && pcap > 0) snprintf(parent_dev, pcap, "/dev/%s", pi.parent);
    return true;
}

/* ---- BCB (misc) capture & safe exit cleanup ---- */

static bool bcb_is_clean_recovery(const uint8_t *misc64k) {
    if (memcmp(misc64k, "boot-recovery", 13) != 0 || misc64k[13] != '\0') return false;
    /* Check bytes 14..31 are NUL and status 32..63 are NUL */
    for (size_t i = 14; i < 64; ++i) {
        if (misc64k[i] != 0) return false;
    }
    /* Recovery argument field 64..831: only empty or "recovery\n" */
    const uint8_t *rec = misc64k + 64;
    bool empty_rec = (rec[0] == '\0');
    bool plain_rec = (memcmp(rec, "recovery\n", 9) == 0 && rec[9] == '\0');
    if (!empty_rec && !plain_rec) return false;
    /* Remainder 832..2047 must be zero */
    for (size_t i = 832; i < BCB_BYTES; ++i) {
        if (misc64k[i] != 0) return false;
    }
    /* Virtual A/B message at offset 32768..32831: must be empty or inactive (status 0/1) */
    const uint8_t *vab = misc64k + 32768;
    bool any_vab = false;
    for (size_t i = 0; i < 64; ++i) {
        if (vab[i] != 0) { any_vab = true; break; }
    }
    if (any_vab) {
        uint32_t magic = (uint32_t)vab[1] | ((uint32_t)vab[2] << 8) | ((uint32_t)vab[3] << 16) | ((uint32_t)vab[4] << 24);
        if (!((vab[0] == 1 || vab[0] == 2) && magic == 0x56740ab0u && (vab[5] == 0 || vab[5] == 1))) {
            return false;
        }
    }
    return true;
}

static void capture_bcb_startup(void) {
    char misc_dev[512];
    uint64_t misc_sz = 0;
    if (!get_partition_devpath("misc", misc_dev, sizeof(misc_dev), &misc_sz, NULL, 0)) return;
    if (misc_sz < 65536) return;

    int fd = open(misc_dev, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return;
    uint8_t *buf = malloc(65536);
    if (!buf) { close(fd); return; }
    bool ok = pread_all(fd, buf, 65536, 0);
    close(fd);
    if (!ok) { free(buf); return; }

    g_bcb.captured = true;
    memcpy(g_bcb.initial_bcb, buf, BCB_BYTES);
    sha256_ctx_t ctx;
    uint8_t digest[32];
    sha256_init(&ctx);
    sha256_update(&ctx, g_bcb.initial_bcb, BCB_BYTES);
    sha256_final(&ctx, digest);
    sha256_to_hex(digest, g_bcb.bcb_sha256);
    g_bcb.is_consumed_recovery = bcb_is_clean_recovery(buf);
    free(buf);
    log_msg("BCB captured: clean_recovery=%d sha256=%.16s", g_bcb.is_consumed_recovery, g_bcb.bcb_sha256);
}

static bool cleanup_bcb_on_exit(char *err, size_t errcap) {
    if (!g_bcb.captured || !g_bcb.is_consumed_recovery) return true;

    char misc_dev[512], parent_dev[128];
    uint64_t misc_sz = 0;
    if (!get_partition_devpath("misc", misc_dev, sizeof(misc_dev), &misc_sz, parent_dev, sizeof(parent_dev))) {
        return true;
    }
    if (misc_sz < 65536) return true;

    uint8_t before[SECTOR_BYTES];
    int rfd = open(misc_dev, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (rfd < 0) { snprintf(err, errcap, "无法读取 misc 分区。"); return false; }
    bool rok = pread_all(rfd, before, SECTOR_BYTES, 0);
    close(rfd);
    if (!rok) { snprintf(err, errcap, "读取 misc 扇区失败。"); return false; }

    /* Only clear if BCB is identical to startup snapshot */
    if (memcmp(before, g_bcb.initial_bcb, BCB_BYTES) != 0) {
        log_msg("BCB changed since startup; preserving misc.");
        return true;
    }

    uint8_t expected[SECTOR_BYTES];
    memcpy(expected, before, SECTOR_BYTES);
    memset(expected, 0, BCB_CMD_BYTES);

    bool ok = false;
    if (parent_dev[0]) set_blk_ro(parent_dev, 0);
    set_blk_ro(misc_dev, 0);

    int wfd = open(misc_dev, O_RDWR | O_CLOEXEC | O_NOFOLLOW);
    if (wfd >= 0) {
        if (pwrite_all(wfd, expected, SECTOR_BYTES, 0) && fsync(wfd) == 0) {
            uint8_t verify[SECTOR_BYTES];
            if (pread_all(wfd, verify, SECTOR_BYTES, 0) && memcmp(verify, expected, SECTOR_BYTES) == 0) {
                ok = true;
                log_msg("BCB boot-recovery cleared and verified.");
            } else {
                pwrite_all(wfd, before, SECTOR_BYTES, 0);
                fsync(wfd);
                snprintf(err, errcap, "misc BCB 清理回读校验失败，已恢复原扇区。");
            }
        } else {
            pwrite_all(wfd, before, SECTOR_BYTES, 0);
            fsync(wfd);
            snprintf(err, errcap, "misc BCB 写入失败，已尝试恢复。");
        }
        close(wfd);
    } else {
        snprintf(err, errcap, "无法打开 misc 分区写入。");
    }

    set_blk_ro(misc_dev, 1);
    if (parent_dev[0]) set_blk_ro(parent_dev, 1);
    return ok;
}

/* ---- linux_boot mount helpers ---- */

static bool mount_store(bool writable, char *dir_out, size_t cap, char *err, size_t errcap) {
    if (g_cfg.test_mode && g_cfg.store_dir[0]) {
        snprintf(dir_out, cap, "%s", g_cfg.store_dir);
        return true;
    }
    char dev[512], parent[128];
    if (!get_partition_devpath("linux_boot", dev, sizeof(dev), NULL, parent, sizeof(parent))) {
        snprintf(err, errcap, "未找到 linux_boot 引导存储分区。");
        return false;
    }
    mkdir("/mnt", 0755);
    mkdir(STORE_MOUNT_POINT, 0755);
    if (writable) {
        if (parent[0]) set_blk_ro(parent, 0);
        set_blk_ro(dev, 0);
    }
    unsigned long flags = MS_NOSUID | MS_NODEV | MS_NOEXEC | (writable ? 0UL : MS_RDONLY);
    if (mount(dev, STORE_MOUNT_POINT, "ext4", flags, NULL) != 0) {
        if (writable) {
            set_blk_ro(dev, 1);
            if (parent[0]) set_blk_ro(parent, 1);
        }
        snprintf(err, errcap, "挂载 linux_boot 失败：%s", strerror(errno));
        return false;
    }
    snprintf(dir_out, cap, "%s", STORE_MOUNT_POINT);
    return true;
}

static void unmount_store(bool was_writable) {
    if (g_cfg.test_mode && g_cfg.store_dir[0]) return;
    umount(STORE_MOUNT_POINT);
    if (was_writable) {
        char dev[512], parent[128];
        if (get_partition_devpath("linux_boot", dev, sizeof(dev), NULL, parent, sizeof(parent))) {
            set_blk_ro(dev, 1);
            if (parent[0]) set_blk_ro(parent, 1);
        }
    }
}

static cJSON *load_registry(const char *store_dir, char *err, size_t errcap) {
    char path[640];
    snprintf(path, sizeof(path), "%s/registry.json", store_dir);
    struct stat st;
    if (lstat(path, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size <= 0 || st.st_size > 256 * 1024) {
        snprintf(err, errcap, "引导存储中缺少有效的 registry.json。");
        return NULL;
    }
    char *buf = malloc((size_t)st.st_size + 1);
    if (!buf) { snprintf(err, errcap, "内存不足。"); return NULL; }
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0 || !pread_all(fd, buf, (size_t)st.st_size, 0)) {
        if (fd >= 0) close(fd);
        free(buf);
        snprintf(err, errcap, "读取 registry.json 失败。");
        return NULL;
    }
    close(fd);
    buf[st.st_size] = '\0';
    cJSON *reg = cJSON_Parse(buf);
    free(buf);
    if (!reg || !cJSON_IsObject(reg)) {
        cJSON_Delete(reg);
        snprintf(err, errcap, "registry.json 格式损坏。");
        return NULL;
    }
    return reg;
}

/* Verify boot.img header magic, type (linux=v2, android=v3/v4), size & SHA-256 */
static bool verify_boot_image_file(const char *img_path, const char *sys_type,
                                   const char *expected_sha256, uint64_t max_part_bytes,
                                   uint64_t *file_bytes_out, char padded_sha256_out[65],
                                   char *err, size_t errcap) {
    struct stat st;
    if (lstat(img_path, &st) != 0 || !S_ISREG(st.st_mode)) {
        snprintf(err, errcap, "目标引导镜像不存在或不是普通文件。");
        return false;
    }
    if (st.st_size <= 4096 || (uint64_t)st.st_size > max_part_bytes) {
        snprintf(err, errcap, "目标引导镜像大小超出 boot_a 分区范围。");
        return false;
    }
    int fd = open(img_path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) {
        snprintf(err, errcap, "无法打开目标引导镜像。");
        return false;
    }

    uint8_t hdr[64];
    if (!pread_all(fd, hdr, sizeof(hdr), 0)) {
        close(fd);
        snprintf(err, errcap, "读取目标引导镜像头部失败。");
        return false;
    }
    if (memcmp(hdr, "ANDROID!", 8) != 0) {
        close(fd);
        snprintf(err, errcap, "目标镜像不是有效的 Android boot 镜像（魔数不符）。");
        return false;
    }
    uint32_t hdr_ver = (uint32_t)hdr[40] | ((uint32_t)hdr[41] << 8) | ((uint32_t)hdr[42] << 16) | ((uint32_t)hdr[43] << 24);
    if (strcmp(sys_type, "linux") == 0 && hdr_ver != 2) {
        close(fd);
        snprintf(err, errcap, "Linux 引导镜像头部版本不符（期望 v2，实得 v%u）。", hdr_ver);
        return false;
    }
    if (strcmp(sys_type, "android") == 0 && hdr_ver != 3 && hdr_ver != 4) {
        close(fd);
        snprintf(err, errcap, "Android 引导镜像头部版本不符（期望 v3/v4，实得 v%u）。", hdr_ver);
        return false;
    }

    uint8_t *chunk = malloc(IO_CHUNK_BYTES);
    if (!chunk) { close(fd); snprintf(err, errcap, "内存不足。"); return false; }

    sha256_ctx_t raw_ctx, pad_ctx;
    sha256_init(&raw_ctx);
    sha256_init(&pad_ctx);

    uint64_t remaining = (uint64_t)st.st_size;
    off_t off = 0;
    while (remaining > 0) {
        size_t todo = remaining > IO_CHUNK_BYTES ? IO_CHUNK_BYTES : (size_t)remaining;
        if (!pread_all(fd, chunk, todo, off)) {
            free(chunk); close(fd);
            snprintf(err, errcap, "校验读取目标引导镜像失败。");
            return false;
        }
        sha256_update(&raw_ctx, chunk, todo);
        sha256_update(&pad_ctx, chunk, todo);
        remaining -= todo;
        off += (off_t)todo;
    }
    close(fd);

    uint8_t raw_digest[32];
    char raw_hex[65];
    sha256_final(&raw_ctx, raw_digest);
    sha256_to_hex(raw_digest, raw_hex);

    if (strcmp(raw_hex, expected_sha256) != 0) {
        free(chunk);
        snprintf(err, errcap, "目标引导镜像 SHA-256 校验失败，已拒绝切换。");
        return false;
    }

    if (padded_sha256_out) {
        memset(chunk, 0, IO_CHUNK_BYTES);
        uint64_t pad_rem = max_part_bytes - (uint64_t)st.st_size;
        while (pad_rem > 0) {
            size_t todo = pad_rem > IO_CHUNK_BYTES ? IO_CHUNK_BYTES : (size_t)pad_rem;
            sha256_update(&pad_ctx, chunk, todo);
            pad_rem -= todo;
        }
        uint8_t pad_digest[32];
        sha256_final(&pad_ctx, pad_digest);
        sha256_to_hex(pad_digest, padded_sha256_out);
    }

    free(chunk);
    if (file_bytes_out) *file_bytes_out = (uint64_t)st.st_size;
    return true;
}

static bool hash_fd_region(int fd, uint64_t total_bytes, char hex_out[65]) {
    uint8_t *chunk = malloc(IO_CHUNK_BYTES);
    if (!chunk) return false;
    sha256_ctx_t ctx;
    sha256_init(&ctx);
    uint64_t rem = total_bytes;
    off_t off = 0;
    while (rem > 0) {
        size_t todo = rem > IO_CHUNK_BYTES ? IO_CHUNK_BYTES : (size_t)rem;
        if (!pread_all(fd, chunk, todo, off)) { free(chunk); return false; }
        sha256_update(&ctx, chunk, todo);
        rem -= todo;
        off += (off_t)todo;
    }
    free(chunk);
    uint8_t digest[32];
    sha256_final(&ctx, digest);
    sha256_to_hex(digest, hex_out);
    return true;
}

/* ---- RPC Handlers ---- */

static cJSON *op_status(void) {
    cJSON *r = cJSON_CreateObject();
    cJSON_AddStringToObject(r, "device", "liuqin");
    cJSON_AddStringToObject(r, "serial", g_serial);
    cJSON_AddStringToObject(r, "slot", g_slot);
    cJSON_AddStringToObject(r, "kernel", g_kernel);
    cJSON_AddStringToObject(r, "build_id", g_build_id);
    cJSON_AddBoolToObject(r, "sealed", all_storage_sealed());
    cJSON_AddStringToObject(r, "phase", g_write_failed ? "write-failed" : "complete");
    cJSON_AddBoolToObject(r, "tablet_boot_switch", !g_write_failed);
    cJSON_AddNumberToObject(r, "fixed_installer_version", g_fixed_installer);

    int bat = read_battery_pct();
    char bat_s[16];
    if (bat >= 0) snprintf(bat_s, sizeof(bat_s), "%d%%", bat);
    else snprintf(bat_s, sizeof(bat_s), "--");
    cJSON_AddStringToObject(r, "battery", bat_s);
    cJSON_AddStringToObject(r, "usb_state", "disconnected");

    /* Backlight percentage */
    char bl_path[512], max_path[512], b1[32], b2[32];
    join_root(bl_path, sizeof(bl_path), "sys/class/backlight/ktz8866-backlight/brightness");
    join_root(max_path, sizeof(max_path), "sys/class/backlight/ktz8866-backlight/max_brightness");
    if (read_text_file(bl_path, b1, sizeof(b1)) && read_text_file(max_path, b2, sizeof(b2))) {
        long cur = strtol(b1, NULL, 10), mx = strtol(b2, NULL, 10);
        if (mx > 0) cJSON_AddNumberToObject(r, "brightness", (int)((cur * 100 + mx / 2) / mx));
    }

    /* Uptime & MemAvailable */
    char up_path[512], mem_path[512], buf[4096];
    join_root(up_path, sizeof(up_path), "proc/uptime");
    int up_sec = 0;
    if (read_text_file(up_path, buf, sizeof(buf))) up_sec = (int)strtod(buf, NULL);
    cJSON_AddNumberToObject(r, "uptime_seconds", up_sec);

    long mem_kib = 0;
    join_root(mem_path, sizeof(mem_path), "proc/meminfo");
    if (read_text_file(mem_path, buf, sizeof(buf))) {
        char *p = strstr(buf, "MemAvailable:");
        if (p) mem_kib = strtol(p + 13, NULL, 10);
    }
    cJSON_AddNumberToObject(r, "memory_available_kib", (double)mem_kib);

    part_info_t parts[256];
    cJSON_AddNumberToObject(r, "partition_count", (double)list_partitions(parts, 256));
    return r;
}

static cJSON *op_partitions(void) {
    part_info_t parts[256];
    size_t n = list_partitions(parts, 256);
    cJSON *r = cJSON_CreateObject();
    cJSON *arr = cJSON_AddArrayToObject(r, "partitions");
    for (size_t i = 0; i < n; ++i) {
        cJSON *o = cJSON_CreateObject();
        cJSON_AddStringToObject(o, "name", parts[i].name);
        cJSON_AddStringToObject(o, "node", parts[i].node);
        cJSON_AddNumberToObject(o, "bytes", (double)parts[i].bytes);
        cJSON_AddBoolToObject(o, "readonly", parts[i].readonly);
        cJSON_AddItemToArray(arr, o);
    }
    return r;
}

static cJSON *op_logs(const cJSON *req) {
    const cJSON *kind_j = cJSON_GetObjectItemCaseSensitive(req, "kind");
    const char *kind = cJSON_IsString(kind_j) ? kind_j->valuestring : "kernel";
    char *text = calloc(1, 32768);
    if (!text) return NULL;
    if (strcmp(kind, "kernel") == 0) {
        FILE *fp = popen(g_cfg.test_mode ? "echo '[test] kernel log'" : "/bin/busybox dmesg 2>&1 | /bin/busybox tail -n 120", "r");
        if (fp) {
            size_t n = fread(text, 1, 32767, fp);
            text[n] = '\0';
            pclose(fp);
        }
    } else {
        read_text_file(LOG_FILE_PATH, text, 32767);
        if (!text[0]) snprintf(text, 32767, "暂无界面运行日志。");
    }
    cJSON *r = cJSON_CreateObject();
    cJSON_AddStringToObject(r, "text", text);
    free(text);
    return r;
}

static cJSON *op_brightness(const cJSON *req, char *err, size_t errcap) {
    const cJSON *pct_j = cJSON_GetObjectItemCaseSensitive(req, "percent");
    if (!cJSON_IsNumber(pct_j)) { snprintf(err, errcap, "亮度参数无效。"); return NULL; }
    int pct = (int)pct_j->valuedouble;
    if (pct < 10 || pct > 100) { snprintf(err, errcap, "亮度范围为 10–100%%。"); return NULL; }
    char bl_path[512], max_path[512], mbuf[32];
    join_root(bl_path, sizeof(bl_path), "sys/class/backlight/ktz8866-backlight/brightness");
    join_root(max_path, sizeof(max_path), "sys/class/backlight/ktz8866-backlight/max_brightness");
    if (read_text_file(max_path, mbuf, sizeof(mbuf))) {
        long mx = strtol(mbuf, NULL, 10);
        if (mx > 0) {
            long val = mx * pct / 100;
            if (val < 1) val = 1;
            FILE *f = fopen(bl_path, "w");
            if (f) { fprintf(f, "%ld\n", val); fclose(f); }
        }
    }
    cJSON *r = cJSON_CreateObject();
    cJSON_AddNumberToObject(r, "brightness", pct);
    return r;
}

static cJSON *op_systems(char *err, size_t errcap) {
    char store_dir[512];
    if (!mount_store(false, store_dir, sizeof(store_dir), err, errcap)) {
        cJSON *empty = cJSON_CreateObject();
        cJSON_AddArrayToObject(empty, "systems");
        cJSON_AddBoolToObject(empty, "can_switch", false);
        cJSON_AddStringToObject(empty, "message", err);
        return empty;
    }
    cJSON *reg = load_registry(store_dir, err, errcap);
    unmount_store(false);
    if (!reg) {
        cJSON *empty = cJSON_CreateObject();
        cJSON_AddArrayToObject(empty, "systems");
        cJSON_AddBoolToObject(empty, "can_switch", false);
        cJSON_AddStringToObject(empty, "message", err);
        return empty;
    }

    const cJSON *def_j = cJSON_GetObjectItemCaseSensitive(reg, "default_id");
    const char *def_id = cJSON_IsString(def_j) ? def_j->valuestring : "";
    const cJSON *sys_arr = cJSON_GetObjectItemCaseSensitive(reg, "systems");

    cJSON *r = cJSON_CreateObject();
    cJSON *rows = cJSON_AddArrayToObject(r, "systems");
    int count = 0;
    /* Put default system first, then others */
    for (int pass = 0; pass < 2; ++pass) {
        const cJSON *s = NULL;
        cJSON_ArrayForEach(s, sys_arr) {
            const cJSON *id_j = cJSON_GetObjectItemCaseSensitive(s, "id");
            const cJSON *name_j = cJSON_GetObjectItemCaseSensitive(s, "name");
            const cJSON *type_j = cJSON_GetObjectItemCaseSensitive(s, "type");
            const cJSON *part_j = cJSON_GetObjectItemCaseSensitive(s, "partition");
            const cJSON *fs_j = cJSON_GetObjectItemCaseSensitive(s, "filesystem");
            if (!cJSON_IsString(id_j) || !cJSON_IsString(name_j) || !cJSON_IsString(type_j)) continue;
            bool is_def = (strcmp(id_j->valuestring, def_id) == 0);
            if ((pass == 0 && !is_def) || (pass == 1 && is_def)) continue;

            cJSON *row = cJSON_CreateObject();
            cJSON_AddStringToObject(row, "id", id_j->valuestring);
            cJSON_AddStringToObject(row, "name", name_j->valuestring);
            cJSON_AddStringToObject(row, "type", type_j->valuestring);
            cJSON_AddStringToObject(row, "partition", cJSON_IsString(part_j) ? part_j->valuestring : "");
            cJSON_AddStringToObject(row, "filesystem", cJSON_IsString(fs_j) ? fs_j->valuestring : "");
            cJSON_AddBoolToObject(row, "is_default", is_def);
            cJSON_AddItemToArray(rows, row);
            count++;
        }
    }
    cJSON_AddBoolToObject(r, "can_switch", count >= 2 && def_id[0] != '\0' && !g_write_failed);
    cJSON_AddStringToObject(r, "message", count == 0 ? "暂无已登记的系统。" : "");
    cJSON_Delete(reg);
    return r;
}

static cJSON *op_prepare_switch(const cJSON *req, char *err, size_t errcap) {
    if (g_write_failed) { snprintf(err, errcap, "上次写入未完成，请留在 Recovery 检查日志。"); return NULL; }
    if (!g_cfg.test_mode && (!g_unlocked || strcmp(g_slot, "a") != 0)) {
        snprintf(err, errcap, "设备未解锁或当前不在 A 槽，拒绝切换。");
        return NULL;
    }
    int bat = read_battery_pct();
    if (g_cfg.min_battery_pct > 0 && bat >= 0 && bat < g_cfg.min_battery_pct) {
        snprintf(err, errcap, "电量低于 %d%%（当前 %d%%），请充电后再切换。", g_cfg.min_battery_pct, bat);
        return NULL;
    }

    const cJSON *sid_j = cJSON_GetObjectItemCaseSensitive(req, "system_id");
    if (!cJSON_IsString(sid_j) || !sid_j->valuestring[0]) {
        snprintf(err, errcap, "缺少目标系统标识。");
        return NULL;
    }

    char boot_a_dev[512];
    uint64_t boot_a_bytes = 0;
    if (!get_partition_devpath("boot_a", boot_a_dev, sizeof(boot_a_dev), &boot_a_bytes, NULL, 0) || boot_a_bytes < 4096) {
        snprintf(err, errcap, "无法定位 boot_a 分区。");
        return NULL;
    }

    char store_dir[512];
    if (!mount_store(false, store_dir, sizeof(store_dir), err, errcap)) return NULL;
    cJSON *reg = load_registry(store_dir, err, errcap);
    if (!reg) { unmount_store(false); return NULL; }

    const cJSON *def_j = cJSON_GetObjectItemCaseSensitive(reg, "default_id");
    const char *def_id = cJSON_IsString(def_j) ? def_j->valuestring : "";
    const cJSON *sys_arr = cJSON_GetObjectItemCaseSensitive(reg, "systems");

    const cJSON *prev = NULL, *target = NULL, *s = NULL;
    cJSON_ArrayForEach(s, sys_arr) {
        const cJSON *id_j = cJSON_GetObjectItemCaseSensitive(s, "id");
        if (!cJSON_IsString(id_j)) continue;
        if (strcmp(id_j->valuestring, def_id) == 0) prev = s;
        if (strcmp(id_j->valuestring, sid_j->valuestring) == 0) target = s;
    }

    if (!target) {
        cJSON_Delete(reg); unmount_store(false);
        snprintf(err, errcap, "未找到目标系统登记。");
        return NULL;
    }
    if (strcmp(sid_j->valuestring, def_id) == 0) {
        cJSON_Delete(reg); unmount_store(false);
        snprintf(err, errcap, "该系统已是当前默认启动项。");
        return NULL;
    }

    const cJSON *t_name = cJSON_GetObjectItemCaseSensitive(target, "name");
    const cJSON *t_type = cJSON_GetObjectItemCaseSensitive(target, "type");
    const cJSON *t_part = cJSON_GetObjectItemCaseSensitive(target, "partition");
    const cJSON *t_img  = cJSON_GetObjectItemCaseSensitive(target, "image");
    const cJSON *t_sha  = cJSON_GetObjectItemCaseSensitive(target, "boot_sha256");

    if (!cJSON_IsString(t_name) || !cJSON_IsString(t_type) || !cJSON_IsString(t_img) ||
        !cJSON_IsString(t_sha) || !valid_rel_image_path(t_img->valuestring) || !valid_sha256_hex(t_sha->valuestring)) {
        cJSON_Delete(reg); unmount_store(false);
        snprintf(err, errcap, "目标系统登记字段无效。");
        return NULL;
    }

    char full_img[768];
    snprintf(full_img, sizeof(full_img), "%s/%s", store_dir, t_img->valuestring);
    uint64_t img_bytes = 0;
    bool ok = verify_boot_image_file(full_img, t_type->valuestring, t_sha->valuestring,
                                     boot_a_bytes, &img_bytes, NULL, err, errcap);
    unmount_store(false);
    if (!ok) { cJSON_Delete(reg); return NULL; }

    const char *prev_name = (prev && cJSON_IsString(cJSON_GetObjectItemCaseSensitive(prev, "name")))
                            ? cJSON_GetObjectItemCaseSensitive(prev, "name")->valuestring : "当前系统";
    const char *prev_part = (prev && cJSON_IsString(cJSON_GetObjectItemCaseSensitive(prev, "partition")))
                            ? cJSON_GetObjectItemCaseSensitive(prev, "partition")->valuestring : "";

    memset(&g_pending, 0, sizeof(g_pending));
    if (!gen_random_hex(g_pending.token, 16)) {
        cJSON_Delete(reg);
        snprintf(err, errcap, "生成确认令牌失败。");
        return NULL;
    }
    g_pending.valid = true;
    snprintf(g_pending.kind, sizeof(g_pending.kind), "switch");
    snprintf(g_pending.boot_id, sizeof(g_pending.boot_id), "%s", g_last_boot_id);
    snprintf(g_pending.system_id, sizeof(g_pending.system_id), "%s", sid_j->valuestring);
    snprintf(g_pending.target_name, sizeof(g_pending.target_name), "%s", t_name->valuestring);
    snprintf(g_pending.target_image, sizeof(g_pending.target_image), "%s", t_img->valuestring);
    snprintf(g_pending.target_type, sizeof(g_pending.target_type), "%s", t_type->valuestring);
    snprintf(g_pending.target_sha256, sizeof(g_pending.target_sha256), "%s", t_sha->valuestring);
    g_pending.target_bytes = img_bytes;
    g_pending.expires_at = mono_now() + TOKEN_TTL_SEC;

    cJSON *r = cJSON_CreateObject();
    cJSON_AddStringToObject(r, "token", g_pending.token);
    cJSON_AddStringToObject(r, "previous_name", prev_name);
    cJSON_AddStringToObject(r, "previous_partition", prev_part);
    cJSON_AddStringToObject(r, "target_name", t_name->valuestring);
    cJSON_AddStringToObject(r, "target_partition", cJSON_IsString(t_part) ? t_part->valuestring : "");
    cJSON_Delete(reg);
    return r;
}

static cJSON *op_execute_switch(const cJSON *req, char *err, size_t errcap) {
    const cJSON *tok_j = cJSON_GetObjectItemCaseSensitive(req, "token");
    if (!g_pending.valid || strcmp(g_pending.kind, "switch") != 0 ||
        !cJSON_IsString(tok_j) || strcmp(tok_j->valuestring, g_pending.token) != 0 ||
        mono_now() > g_pending.expires_at || strcmp(g_pending.boot_id, g_last_boot_id) != 0) {
        g_pending.valid = false;
        snprintf(err, errcap, "确认令牌无效或已过期，请重新选择系统。");
        return NULL;
    }
    pending_confirm_t plan = g_pending;
    g_pending.valid = false;

    char boot_a_dev[512], boot_parent[128];
    uint64_t boot_a_bytes = 0;
    if (!get_partition_devpath("boot_a", boot_a_dev, sizeof(boot_a_dev), &boot_a_bytes, boot_parent, sizeof(boot_parent))) {
        snprintf(err, errcap, "无法定位 boot_a 分区。");
        return NULL;
    }

    char store_dir[512];
    if (!mount_store(true, store_dir, sizeof(store_dir), err, errcap)) return NULL;

    /* Re-verify target boot.img & compute expected zero-padded partition SHA-256 */
    char full_img[768];
    snprintf(full_img, sizeof(full_img), "%s/%s", store_dir, plan.target_image);
    uint64_t img_bytes = 0;
    char expected_padded_sha[65];
    if (!verify_boot_image_file(full_img, plan.target_type, plan.target_sha256,
                                boot_a_bytes, &img_bytes, expected_padded_sha, err, errcap)) {
        unmount_store(true);
        return NULL;
    }

    cJSON *reg = load_registry(store_dir, err, errcap);
    if (!reg) { unmount_store(true); return NULL; }

    /* Save pre-switch boot_a backup into linux_boot/transactions/last-boot-a-backup.img */
    char tx_dir[640], backup_path[768];
    snprintf(tx_dir, sizeof(tx_dir), "%s/transactions", store_dir);
    mkdir(tx_dir, 0755);
    snprintf(backup_path, sizeof(backup_path), "%s/last-boot-a-backup.img", tx_dir);

    int boot_rfd = open(boot_a_dev, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    int bkp_fd = open(backup_path, O_RDWR | O_CREAT | O_TRUNC | O_CLOEXEC | O_NOFOLLOW, 0600);
    uint8_t *chunk = malloc(IO_CHUNK_BYTES);
    if (boot_rfd < 0 || bkp_fd < 0 || !chunk) {
        if (boot_rfd >= 0) close(boot_rfd);
        if (bkp_fd >= 0) close(bkp_fd);
        free(chunk); cJSON_Delete(reg); unmount_store(true);
        snprintf(err, errcap, "无法创建切换前 boot_a 备份。");
        return NULL;
    }

    sha256_ctx_t bkp_ctx;
    sha256_init(&bkp_ctx);
    uint64_t rem = boot_a_bytes;
    off_t off = 0;
    bool bkp_ok = true;
    while (rem > 0) {
        size_t todo = rem > IO_CHUNK_BYTES ? IO_CHUNK_BYTES : (size_t)rem;
        if (!pread_all(boot_rfd, chunk, todo, off) || !write_all(bkp_fd, chunk, todo)) {
            bkp_ok = false; break;
        }
        sha256_update(&bkp_ctx, chunk, todo);
        rem -= todo; off += (off_t)todo;
    }
    if (bkp_ok && fsync(bkp_fd) != 0) bkp_ok = false;
    close(boot_rfd);
    if (!bkp_ok) {
        close(bkp_fd); free(chunk); cJSON_Delete(reg); unmount_store(true);
        snprintf(err, errcap, "备份当前 boot_a 失败，未执行任何写入。");
        return NULL;
    }
    uint8_t bkp_digest[32];
    char bkp_sha[65];
    sha256_final(&bkp_ctx, bkp_digest);
    sha256_to_hex(bkp_digest, bkp_sha);

    /* Open target image for streaming into boot_a */
    int img_fd = open(full_img, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (img_fd < 0) {
        close(bkp_fd); free(chunk); cJSON_Delete(reg); unmount_store(true);
        snprintf(err, errcap, "无法打开目标引导镜像。");
        return NULL;
    }

    /* Block termination signals during critical boot_a write */
    sigset_t block_set, old_set;
    sigemptyset(&block_set);
    sigaddset(&block_set, SIGINT);
    sigaddset(&block_set, SIGTERM);
    sigaddset(&block_set, SIGHUP);
    sigprocmask(SIG_BLOCK, &block_set, &old_set);

    if (boot_parent[0]) set_blk_ro(boot_parent, 0);
    set_blk_ro(boot_a_dev, 0);

    bool switched = false;
    int boot_wfd = open(boot_a_dev, O_RDWR | O_CLOEXEC | O_NOFOLLOW);
    if (boot_wfd < 0) {
        snprintf(err, errcap, "无法以写入模式打开 boot_a。");
    } else {
        bool write_ok = true;
        rem = img_bytes;
        off = 0;
        while (rem > 0) {
            size_t todo = rem > IO_CHUNK_BYTES ? IO_CHUNK_BYTES : (size_t)rem;
            if (!pread_all(img_fd, chunk, todo, off) || !pwrite_all(boot_wfd, chunk, todo, off)) {
                write_ok = false; break;
            }
            rem -= todo; off += (off_t)todo;
        }
        /* Zero-pad remainder of boot_a */
        if (write_ok && boot_a_bytes > img_bytes) {
            memset(chunk, 0, IO_CHUNK_BYTES);
            rem = boot_a_bytes - img_bytes;
            while (rem > 0) {
                size_t todo = rem > IO_CHUNK_BYTES ? IO_CHUNK_BYTES : (size_t)rem;
                if (!pwrite_all(boot_wfd, chunk, todo, off)) { write_ok = false; break; }
                rem -= todo; off += (off_t)todo;
            }
        }
        if (write_ok && fsync(boot_wfd) != 0) write_ok = false;

        char actual_sha[65] = {0};
        if (write_ok && !g_cfg.inject_readback_fail && hash_fd_region(boot_wfd, boot_a_bytes, actual_sha) &&
            strcmp(actual_sha, expected_padded_sha) == 0) {
            switched = true;
            log_msg("boot_a switched to %s (%s) and readback verified (%.16s).",
                    plan.target_name, plan.system_id, actual_sha);
        } else {
            log_msg("ERROR: boot_a write or readback mismatch! Rolling back to backup %.16s...", bkp_sha);
            bool rb_ok = true;
            rem = boot_a_bytes; off = 0;
            while (rem > 0) {
                size_t todo = rem > IO_CHUNK_BYTES ? IO_CHUNK_BYTES : (size_t)rem;
                if (!pread_all(bkp_fd, chunk, todo, off) || !pwrite_all(boot_wfd, chunk, todo, off)) {
                    rb_ok = false; break;
                }
                rem -= todo; off += (off_t)todo;
            }
            char rb_sha[65] = {0};
            if (rb_ok && fsync(boot_wfd) == 0 && hash_fd_region(boot_wfd, boot_a_bytes, rb_sha) &&
                strcmp(rb_sha, bkp_sha) == 0) {
                snprintf(err, errcap, "boot_a 写后回读校验失败，已自动回滚为原系统镜像。");
            } else {
                g_write_failed = true;
                snprintf(err, errcap, "boot_a 写入及回滚校验均异常，请勿重启并查看日志！");
            }
        }
        close(boot_wfd);
    }

    set_blk_ro(boot_a_dev, 1);
    if (boot_parent[0]) set_blk_ro(boot_parent, 1);
    sigprocmask(SIG_SETMASK, &old_set, NULL);

    close(img_fd);
    close(bkp_fd);
    free(chunk);

    if (!switched) {
        cJSON_Delete(reg);
        unmount_store(true);
        return NULL;
    }

    /* Atomically commit default_id into registry.json */
    cJSON_ReplaceItemInObjectCaseSensitive(reg, "default_id", cJSON_CreateString(plan.system_id));
    char *serialized = cJSON_Print(reg);
    cJSON_Delete(reg);

    char tmp_reg[768], dst_reg[768];
    snprintf(tmp_reg, sizeof(tmp_reg), "%s/registry.json.tmp", store_dir);
    snprintf(dst_reg, sizeof(dst_reg), "%s/registry.json", store_dir);
    bool reg_ok = false;
    if (serialized) {
        int rfd = open(tmp_reg, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC | O_NOFOLLOW, 0644);
        if (rfd >= 0) {
            if (write_all(rfd, serialized, strlen(serialized)) && write_all(rfd, "\n", 1) && fsync(rfd) == 0) {
                if (rename(tmp_reg, dst_reg) == 0) reg_ok = true;
            }
            close(rfd);
        }
        free(serialized);
    }

    /* Append audit log line */
    char slog[768];
    snprintf(slog, sizeof(slog), "%s/switch.log", tx_dir);
    FILE *lf = fopen(slog, "a");
    if (lf) {
        fprintf(lf, "switched_to=%s image_sha256=%s boot_a_sha256=%s prev_boot_a=%s\n",
                plan.system_id, plan.target_sha256, expected_padded_sha, bkp_sha);
        fflush(lf);
        fsync(fileno(lf));
        fclose(lf);
    }
    sync();
    unmount_store(true);

    if (!reg_ok) {
        g_write_failed = true;
        snprintf(err, errcap, "boot_a 已切换，但 registry.json 提交失败，请检查引导存储。");
        return NULL;
    }

    cJSON *r = cJSON_CreateObject();
    cJSON_AddStringToObject(r, "default_id", plan.system_id);
    cJSON_AddStringToObject(r, "target_name", plan.target_name);
    return r;
}

static cJSON *op_prepare_exit(const cJSON *req, char *err, size_t errcap) {
    if (g_write_failed) { snprintf(err, errcap, "上次写入未完成，请留在 Recovery 排查。"); return NULL; }
    const cJSON *act_j = cJSON_GetObjectItemCaseSensitive(req, "action");
    if (!cJSON_IsString(act_j)) { snprintf(err, errcap, "缺少电源操作类型。"); return NULL; }
    const char *act = act_j->valuestring;
    const char *mapped = NULL;
    if (strcmp(act, "system") == 0) mapped = "normal";
    else if (strcmp(act, "fastboot") == 0) mapped = "bootloader";
    else if (strcmp(act, "poweroff") == 0) mapped = "poweroff";
    else { snprintf(err, errcap, "未知电源操作。"); return NULL; }

    memset(&g_pending, 0, sizeof(g_pending));
    if (!gen_random_hex(g_pending.token, 16)) { snprintf(err, errcap, "生成令牌失败。"); return NULL; }
    g_pending.valid = true;
    snprintf(g_pending.kind, sizeof(g_pending.kind), "exit");
    snprintf(g_pending.boot_id, sizeof(g_pending.boot_id), "%s", g_last_boot_id);
    snprintf(g_pending.exit_action, sizeof(g_pending.exit_action), "%s", mapped);
    g_pending.expires_at = mono_now() + TOKEN_TTL_SEC;

    cJSON *r = cJSON_CreateObject();
    cJSON_AddStringToObject(r, "token", g_pending.token);
    cJSON_AddStringToObject(r, "action", act);
    cJSON_AddNumberToObject(r, "expires_seconds", TOKEN_TTL_SEC);
    return r;
}

static cJSON *op_execute_exit(const cJSON *req, char *err, size_t errcap) {
    const cJSON *tok_j = cJSON_GetObjectItemCaseSensitive(req, "token");
    if (!g_pending.valid || strcmp(g_pending.kind, "exit") != 0 ||
        !cJSON_IsString(tok_j) || strcmp(tok_j->valuestring, g_pending.token) != 0 ||
        mono_now() > g_pending.expires_at || strcmp(g_pending.boot_id, g_last_boot_id) != 0) {
        g_pending.valid = false;
        snprintf(err, errcap, "确认令牌无效或已过期，请重试。");
        return NULL;
    }
    char action[32];
    snprintf(action, sizeof(action), "%s", g_pending.exit_action);
    g_pending.valid = false;

    if (!cleanup_bcb_on_exit(err, errcap)) return NULL;

    if (!g_cfg.test_mode) {
        log_msg("Executing power action: %s", action);
        pid_t pid = fork();
        if (pid == 0) {
            execl(g_cfg.power_bin, g_cfg.power_bin, action, (char *)NULL);
            _exit(127);
        } else if (pid > 0) {
            int st = 0;
            waitpid(pid, &st, 0);
        }
    }
    cJSON *r = cJSON_CreateObject();
    cJSON_AddStringToObject(r, "message", "正在退出 Recovery");
    cJSON_AddStringToObject(r, "action", action);
    return r;
}

static cJSON *dispatch_request(const cJSON *req, char *err, size_t errcap) {
    const cJSON *op_j = cJSON_GetObjectItemCaseSensitive(req, "op");
    if (!cJSON_IsString(op_j)) { snprintf(err, errcap, "请求缺少 op 字段。"); return NULL; }
    const char *op = op_j->valuestring;

    if (strcmp(op, "status") == 0) return op_status();
    if (strcmp(op, "partitions") == 0) return op_partitions();
    if (strcmp(op, "logs") == 0) return op_logs(req);
    if (strcmp(op, "brightness") == 0) return op_brightness(req, err, errcap);
    if (strcmp(op, "systems") == 0) return op_systems(err, errcap);
    if (strcmp(op, "prepare_switch") == 0) return op_prepare_switch(req, err, errcap);
    if (strcmp(op, "execute_switch") == 0) return op_execute_switch(req, err, errcap);
    if (strcmp(op, "prepare_exit") == 0) return op_prepare_exit(req, err, errcap);
    if (strcmp(op, "execute_exit") == 0) return op_execute_exit(req, err, errcap);
    if (strcmp(op, "export_logs") == 0) {
        cJSON *r = cJSON_CreateObject();
        cJSON_AddStringToObject(r, "message", "日志已保存在 /run/liuqin-recovery.log。");
        return r;
    }
    snprintf(err, errcap, "不支持此维护操作。");
    return NULL;
}

static void handle_client(int cfd) {
    struct timeval tv = { .tv_sec = 5, .tv_usec = 0 };
    setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(cfd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    char buf[MAX_REQ_BYTES + 1];
    size_t used = 0;
    while (used < MAX_REQ_BYTES) {
        ssize_t n = recv(cfd, buf + used, MAX_REQ_BYTES - used, 0);
        if (n <= 0) break;
        used += (size_t)n;
        if (memchr(buf, '\n', used)) break;
    }
    buf[used] = '\0';

    cJSON *env = cJSON_CreateObject();
    char err[512] = "请求处理失败。";
    cJSON *req = (used > 0 && buf[used - 1] == '\n') ? cJSON_Parse(buf) : NULL;
    if (!req || !cJSON_IsObject(req)) {
        cJSON_AddBoolToObject(env, "ok", false);
        cJSON_AddStringToObject(env, "error", "请求格式无效。");
    } else {
        cJSON *res = dispatch_request(req, err, sizeof(err));
        if (res) {
            cJSON_AddBoolToObject(env, "ok", true);
            cJSON_AddItemToObject(env, "result", res);
        } else {
            cJSON_AddBoolToObject(env, "ok", false);
            cJSON_AddStringToObject(env, "error", err);
        }
    }
    cJSON_Delete(req);

    char *wire = cJSON_PrintUnformatted(env);
    cJSON_Delete(env);
    if (wire) {
        size_t wl = strlen(wire);
        write_all(cfd, wire, wl);
        write_all(cfd, "\n", 1);
        free(wire);
    }
}

int main(int argc, char **argv) {
    memset(&g_cfg, 0, sizeof(g_cfg));
    snprintf(g_cfg.root_dir, sizeof(g_cfg.root_dir), "/");
    snprintf(g_cfg.socket_path, sizeof(g_cfg.socket_path), "%s", DEFAULT_SOCKET_PATH);
    snprintf(g_cfg.power_bin, sizeof(g_cfg.power_bin), "/usr/sbin/liuqin-ui-power");
    g_cfg.min_battery_pct = MIN_BATTERY_PCT;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--test-mode") == 0) g_cfg.test_mode = true;
        else if (strcmp(argv[i], "--inject-readback-fail") == 0) g_cfg.inject_readback_fail = true;
        else if (strcmp(argv[i], "--root") == 0 && i + 1 < argc) snprintf(g_cfg.root_dir, sizeof(g_cfg.root_dir), "%s", argv[++i]);
        else if (strcmp(argv[i], "--socket") == 0 && i + 1 < argc) snprintf(g_cfg.socket_path, sizeof(g_cfg.socket_path), "%s", argv[++i]);
        else if (strcmp(argv[i], "--store-dir") == 0 && i + 1 < argc) snprintf(g_cfg.store_dir, sizeof(g_cfg.store_dir), "%s", argv[++i]);
        else if (strcmp(argv[i], "--boot-a") == 0 && i + 1 < argc) snprintf(g_cfg.boot_a_path, sizeof(g_cfg.boot_a_path), "%s", argv[++i]);
        else if (strcmp(argv[i], "--misc") == 0 && i + 1 < argc) snprintf(g_cfg.misc_path, sizeof(g_cfg.misc_path), "%s", argv[++i]);
        else if (strcmp(argv[i], "--min-battery") == 0 && i + 1 < argc) g_cfg.min_battery_pct = atoi(argv[++i]);
    }

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = handle_sig;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = 0; /* Do NOT set SA_RESTART so accept() wakes on SIGTERM/SIGINT */
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);

    load_device_identity();
    if (!g_cfg.test_mode) {
        seal_all_storage();
    }
    capture_bcb_startup();

    unlink(g_cfg.socket_path);
    int sfd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (sfd < 0) { perror("socket"); return 1; }
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (strlen(g_cfg.socket_path) >= sizeof(addr.sun_path)) {
        fprintf(stderr, "socket path too long\n");
        close(sfd);
        return 1;
    }
    snprintf(addr.sun_path, sizeof(addr.sun_path), "%.107s", g_cfg.socket_path);
    if (bind(sfd, (struct sockaddr *)&addr, sizeof(addr)) != 0) { perror("bind"); close(sfd); return 1; }
    chmod(g_cfg.socket_path, 0600);
    if (listen(sfd, 16) != 0) { perror("listen"); close(sfd); return 1; }

    log_msg("Listening on %s (test_mode=%d slot=%s unlocked=%d)", g_cfg.socket_path, g_cfg.test_mode, g_slot, g_unlocked);

    while (!g_stop) {
        int cfd = accept(sfd, NULL, NULL);
        if (cfd < 0) {
            if (errno == EINTR) continue;
            break;
        }
        handle_client(cfd);
        close(cfd);
    }

    close(sfd);
    unlink(g_cfg.socket_path);
    return 0;
}
