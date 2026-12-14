#!/usr/bin/env python3
# BakaSU manual hook 适配补丁
# 用法: python3 apply_bakasu_patch.py <kernel_dir>
import sys, re
from pathlib import Path

KDIR = Path(sys.argv[1] if len(sys.argv) > 1 else "/root/kbuild/android_gki_kernel_5.10_common")
changed = []
failed = []

def patch(rel, old, new, must=True, tag=""):
    p = KDIR / rel
    if not p.exists():
        failed.append(f"{rel}: 文件不存在"); return False
    txt = p.read_text(encoding="utf-8", errors="surrogateescape")
    if old not in txt:
        if must:
            failed.append(f"{rel}: 未找到目标片段 [{tag}]")
        return False
    txt = txt.replace(old, new, 1)
    p.write_text(txt, encoding="utf-8", errors="surrogateescape")
    changed.append(f"{rel}: {tag}")
    return True

# ── 1. 全局替换条件宏 ──────────────────────────────
COND_PATTERNS = [
    (r"#if defined\(CONFIG_KSU\) && !defined\(CONFIG_KSU_WITH_KPROBES\)",
     "#ifdef CONFIG_KSU_MANUAL_HOOK"),
    (r"#if defined CONFIG_KSU && !defined\(CONFIG_KSU_WITH_KPROBES\)",
     "#ifdef CONFIG_KSU_MANUAL_HOOK"),
    (r"#if defined\(CONFIG_KSU\) && defined\(CONFIG_COMPAT\) && !defined\(CONFIG_KSU_WITH_KPROBES\)",
     "#if defined(CONFIG_KSU_MANUAL_HOOK) && defined(CONFIG_COMPAT)"),
]
targets = [
    "fs/read_write.c", "fs/exec.c", "fs/open.c", "fs/stat.c",
    "drivers/input/input.c", "drivers/tty/pty.c",
]
for rel in targets:
    p = KDIR / rel
    if not p.exists():
        failed.append(f"{rel}: 不存在"); continue
    txt = p.read_text(encoding="utf-8", errors="surrogateescape")
    orig = txt
    n = 0
    for pat, rep in COND_PATTERNS:
        txt, k = re.subn(pat, rep, txt)
        n += k
    if txt != orig:
        p.write_text(txt, encoding="utf-8", errors="surrogateescape")
        changed.append(f"{rel}: 条件宏 x{n}")

# ── 2. fs/read_write.c: ksu_vfs_read_hook -> ksu_init_rc_hook ──
patch("fs/read_write.c",
      "extern bool ksu_vfs_read_hook __read_mostly;",
      "extern bool ksu_init_rc_hook __read_mostly;",
      tag="vfs_read_hook -> init_rc_hook")
patch("fs/read_write.c",
      "if (unlikely(ksu_vfs_read_hook))",
      "if (unlikely(ksu_init_rc_hook))",
      tag="调用点改名")

# ── 3. fs/exec.c: 换成 BakaSU 的 execveat/post_execveat ──
old_decl = """extern bool ksu_execveat_hook __read_mostly;
extern int ksu_handle_execve_sucompat(int *fd, const char __user **filename_user,
			       void *__never_use_argv, void *__never_use_envp,
			       int *__never_use_flags);
extern int ksu_handle_execve_ksud(const char __user *filename_user,
			const char __user *const __user *__argv);"""
new_decl = """extern int ksu_handle_execveat(int *fd, struct filename **filename_ptr,
				void *argv, void *envp, int *flags);
extern int ksu_handle_post_execveat(int *fd, struct filename **filename_ptr,
				void *argv, void *envp, int *flags, int *retval);"""
patch("fs/exec.c", old_decl, new_decl, tag="声明替换")

# sys_execve 里的调用
old_call = """	if (unlikely(ksu_execveat_hook))
		ksu_handle_execve_ksud(filename, argv);
	else
		ksu_handle_execve_sucompat((int *)AT_FDCWD, &filename, NULL, NULL, NULL);"""
new_call = """	ksu_handle_execveat((int *)AT_FDCWD, &filename, (void *)&argv, (void *)&envp, NULL);"""
patch("fs/exec.c", old_call, new_call, tag="sys_execve 调用")

# compat 版本
old_compat = """	if (!ksu_execveat_hook)
		ksu_handle_execve_sucompat((int *)AT_FDCWD, &filename, NULL, NULL, NULL); /* 32-bit su support */"""
new_compat = """	ksu_handle_execveat((int *)AT_FDCWD, &filename, (void *)&argv, (void *)&envp, NULL);"""
patch("fs/exec.c", old_compat, new_compat, tag="compat 调用")

# ── 4. fs/stat.c: 补 newfstat_ret / fstat64_ret 声明 ──
stat_anchor = "extern int ksu_handle_stat(int *dfd, const char __user **filename_user, int *flags);"
stat_extra = stat_anchor + """
extern void ksu_handle_newfstat_ret(unsigned int *fd, struct stat __user **statbuf_ptr);
#if defined(__ARCH_WANT_STAT64) || defined(__ARCH_WANT_COMPAT_STAT64)
extern void ksu_handle_fstat64_ret(unsigned long *fd, struct stat64 __user **statbuf_ptr);
#endif"""
patch("fs/stat.c", stat_anchor, stat_extra, tag="newfstat_ret/fstat64_ret 声明")

# newfstatat 的调用点
old_stat_call = "	ksu_handle_stat(&dfd, &filename, &flag);"
new_stat_call = """	ksu_handle_stat(&dfd, &filename, &flag);"""
# 已有，不用改；只补 ret hook（在 return 前）
# 尝试在 newfstatat 函数里 return cp_new_stat 前后加 —— 保守跳过

# ── 5. kernel/reboot.c: 加 ksu_handle_sys_reboot ──
patch("kernel/reboot.c",
      "SYSCALL_DEFINE4(reboot, int, magic1, int, magic2, unsigned int, cmd,",
      """#ifdef CONFIG_KSU_MANUAL_HOOK
extern int ksu_handle_sys_reboot(int magic1, int magic2, unsigned int cmd, void __user **arg);
#endif

SYSCALL_DEFINE4(reboot, int, magic1, int, magic2, unsigned int, cmd,""",
      tag="sys_reboot 声明")

patch("kernel/reboot.c",
      """	char buffer[256];
	int ret = 0;
""",
      """	char buffer[256];
	int ret = 0;

#ifdef CONFIG_KSU_MANUAL_HOOK
	ksu_handle_sys_reboot(magic1, magic2, cmd, &arg);
#endif
""",
      tag="sys_reboot 调用")

print("=== 已修改 ===")
for c in changed: print("  ✓", c)
print(f"\n=== 失败 {len(failed)} 项 ===")
for f in failed: print("  ✗", f)
print(f"\n总计: 成功 {len(changed)}, 失败 {len(failed)}")
