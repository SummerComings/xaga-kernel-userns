#!/usr/bin/env python3
# BakaSU manual hook 适配补丁 v2（修正 execve hook 位置）
import sys, re
from pathlib import Path

KDIR = Path(sys.argv[1] if len(sys.argv) > 1 else "/root/kbuild/android_gki_kernel_5.10_common")
changed, failed = [], []

def patch(rel, old, new, tag="", must=True, count=1):
    p = KDIR / rel
    if not p.exists():
        failed.append(f"{rel}: 文件不存在"); return False
    txt = p.read_text(encoding="utf-8", errors="surrogateescape")
    if old not in txt:
        if must: failed.append(f"{rel}: 未找到 [{tag}]")
        return False
    txt = txt.replace(old, new, count)
    p.write_text(txt, encoding="utf-8", errors="surrogateescape")
    changed.append(f"{rel}: {tag}")
    return True

# ── 1. 条件宏 → CONFIG_KSU_MANUAL_HOOK ──
COND = [
    (r"#if defined\(CONFIG_KSU\) && !defined\(CONFIG_KSU_WITH_KPROBES\)", "#ifdef CONFIG_KSU_MANUAL_HOOK"),
    (r"#if defined CONFIG_KSU && !defined\(CONFIG_KSU_WITH_KPROBES\)", "#ifdef CONFIG_KSU_MANUAL_HOOK"),
    (r"#if defined\(CONFIG_KSU\) && defined\(CONFIG_COMPAT\) && !defined\(CONFIG_KSU_WITH_KPROBES\)",
     "#if defined(CONFIG_KSU_MANUAL_HOOK) && defined(CONFIG_COMPAT)"),
]
for rel in ["fs/read_write.c","fs/exec.c","fs/open.c","fs/stat.c",
            "drivers/input/input.c","drivers/tty/pty.c"]:
    p = KDIR / rel
    if not p.exists(): failed.append(f"{rel}: 不存在"); continue
    txt = p.read_text(encoding="utf-8", errors="surrogateescape"); orig = txt; n = 0
    for pat, rep in COND:
        txt, k = re.subn(pat, rep, txt); n += k
    if txt != orig:
        p.write_text(txt, encoding="utf-8", errors="surrogateescape")
        changed.append(f"{rel}: 条件宏 x{n}")

# ── 2. read_write.c: vfs_read_hook → init_rc_hook ──
patch("fs/read_write.c", "extern bool ksu_vfs_read_hook __read_mostly;",
      "extern bool ksu_init_rc_hook __read_mostly;", "vfs_read_hook→init_rc_hook")
patch("fs/read_write.c", "if (unlikely(ksu_vfs_read_hook))",
      "if (unlikely(ksu_init_rc_hook))", "调用点改名")

# ── 3. exec.c: 声明替换 ──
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
# 旧声明原样删除（不用再替换成新声明，因为新声明要放到 do_execve 前面）
patch("fs/exec.c", old_decl, "", "删除旧声明")

# 在 do_execve 定义前插入新声明
patch("fs/exec.c",
      "static int do_execve(struct filename *filename,",
      """#ifdef CONFIG_KSU_MANUAL_HOOK
extern int ksu_handle_execveat(int *fd, struct filename **filename_ptr,
				void *argv, void *envp, int *flags);
extern int ksu_handle_post_execveat(int *fd, struct filename **filename_ptr,
				void *argv, void *envp, int *flags, int *retval);
#endif

static int do_execve(struct filename *filename,""",
      "do_execve 前插入声明")

# ── 4. exec.c: syscall 层的旧 hook 调用 → 删除（hook 移到 do_execve）──
old_syscall_hook = """#ifdef CONFIG_KSU_MANUAL_HOOK
	if (unlikely(ksu_execveat_hook))
		ksu_handle_execve_ksud(filename, argv);
	else
		ksu_handle_execve_sucompat((int *)AT_FDCWD, &filename, NULL, NULL, NULL);
#endif
"""
patch("fs/exec.c", old_syscall_hook, "", "删除 syscall 层 hook")

old_compat_hook = """#ifdef CONFIG_KSU_MANUAL_HOOK
	if (!ksu_execveat_hook)
		ksu_handle_execve_sucompat((int *)AT_FDCWD, &filename, NULL, NULL, NULL); /* 32-bit su support */
#endif
"""
patch("fs/exec.c", old_compat_hook, "", "删除 compat syscall hook")

# ── 5. exec.c: do_execve / compat_do_execve 里加 hook ──
# do_execve
old_body = """	struct user_arg_ptr argv = { .ptr.native = __argv };
	struct user_arg_ptr envp = { .ptr.native = __envp };
	return do_execveat_common(AT_FDCWD, filename, argv, envp, 0);
}"""
new_body = """	struct user_arg_ptr argv = { .ptr.native = __argv };
	struct user_arg_ptr envp = { .ptr.native = __envp };
#ifdef CONFIG_KSU_MANUAL_HOOK
	{
		int __ret;
		ksu_handle_execveat((int *)AT_FDCWD, &filename, &argv, &envp, NULL);
		__ret = do_execveat_common(AT_FDCWD, filename, argv, envp, 0);
		ksu_handle_post_execveat((int *)AT_FDCWD, &filename, &argv, &envp, NULL, &__ret);
		return __ret;
	}
#else
	return do_execveat_common(AT_FDCWD, filename, argv, envp, 0);
#endif
}"""
patch("fs/exec.c", old_body, new_body, "do_execve 加 hook")

# compat_do_execve
old_compat_body = """	struct user_arg_ptr envp = {
		.is_compat = true,
		.ptr.compat = __envp,
	};
	return do_execveat_common(AT_FDCWD, filename, argv, envp, 0);
}"""
new_compat_body = """	struct user_arg_ptr envp = {
		.is_compat = true,
		.ptr.compat = __envp,
	};
#ifdef CONFIG_KSU_MANUAL_HOOK
	{
		int __ret;
		ksu_handle_execveat((int *)AT_FDCWD, &filename, &argv, &envp, NULL);
		__ret = do_execveat_common(AT_FDCWD, filename, argv, envp, 0);
		ksu_handle_post_execveat((int *)AT_FDCWD, &filename, &argv, &envp, NULL, &__ret);
		return __ret;
	}
#else
	return do_execveat_common(AT_FDCWD, filename, argv, envp, 0);
#endif
}"""
patch("fs/exec.c", old_compat_body, new_compat_body, "compat_do_execve 加 hook")

# ── 6. stat.c: 补 ret hook 声明 ──
stat_anchor = "extern int ksu_handle_stat(int *dfd, const char __user **filename_user, int *flags);"
stat_extra = stat_anchor + """
extern void ksu_handle_newfstat_ret(unsigned int *fd, struct stat __user **statbuf_ptr);
#if defined(__ARCH_WANT_STAT64) || defined(__ARCH_WANT_COMPAT_STAT64)
extern void ksu_handle_fstat64_ret(unsigned long *fd, struct stat64 __user **statbuf_ptr);
#endif"""
patch("fs/stat.c", stat_anchor, stat_extra, "newfstat_ret/fstat64_ret 声明")

# ── 7. reboot.c ──
patch("kernel/reboot.c",
      "SYSCALL_DEFINE4(reboot, int, magic1, int, magic2, unsigned int, cmd,",
      """#ifdef CONFIG_KSU_MANUAL_HOOK
extern int ksu_handle_sys_reboot(int magic1, int magic2, unsigned int cmd, void __user **arg);
#endif

SYSCALL_DEFINE4(reboot, int, magic1, int, magic2, unsigned int, cmd,""",
      "sys_reboot 声明")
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
      "sys_reboot 调用")

print("=== 已修改 ===")
for c in changed: print("  ✓", c)
print(f"\n=== 失败 {len(failed)} 项 ===")
for f in failed: print("  ✗", f)
print(f"\n总计: 成功 {len(changed)}, 失败 {len(failed)}")
sys.exit(1 if failed else 0)
