"""Read-only, workspace-scoped data for remote callers."""

import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess

from . import routing


_MAX_DOCUMENT_BYTES = 64 * 1024
_RULE_NAMES = ("AGENTS.md", "CLAUDE.md")


def _args(args, count):
    if not isinstance(args, list) or len(args) != count or any(
        not isinstance(value, str) for value in args
    ):
        raise ValueError("操作参数无效")
    return args


def _memory_total_bytes():
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if isinstance(pages, int) and isinstance(page_size, int):
            return pages * page_size
    except (OSError, ValueError, KeyError):
        pass
    if platform.system() == "Darwin":
        try:
            return int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"],timeout=3))
        except (ValueError,OSError,subprocess.SubprocessError):
            pass
    return None


def _disk_available_bytes(root):
    usage = os.statvfs(root)
    return usage.f_bavail * usage.f_frsize


def _git_text(root, *git_args):
    git = shutil.which("git")
    if git is None:
        return None

    # Keep Git focused on the selected directory and avoid inheriting ambient
    # GIT_* overrides or loading user/system configuration.
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_OPTIONAL_LOCKS": "0",
    }
    try:
        result = subprocess.run(
            [git, "-C", str(root), "-c", "core.fsmonitor=false", *git_args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def _git_info(root):
    head = _git_text(root, "rev-parse", "--verify", "HEAD")
    branch = _git_text(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    status = _git_text(
        root, "status", "--porcelain=v1", "--untracked-files=normal"
    )
    return {
        "head": head,
        "branch": branch,
        "dirty": None if status is None else bool(status),
    }


def _info(root):
    try:
        disk_available = _disk_available_bytes(root)
    except OSError as exc:
        raise ValueError("无法读取工作空间磁盘可用量") from exc
    return {
        "os": platform.system(),
        "arch": platform.machine(),
        "cpu_count": os.cpu_count(),
        "memory_total_bytes": _memory_total_bytes(),
        "disk_available_bytes": disk_available,
        "nvidia_smi_available": shutil.which("nvidia-smi") is not None,
        "git": _git_info(root),
    }


def _catalog():
    try:
        return routing.load()
    except (OSError, RuntimeError) as exc:
        raise ValueError("技能路由索引不可用") from exc


def _read_document(path):
    if path.suffix != ".md":
        raise ValueError("只允许读取 .md 文件")
    if not hasattr(os, "O_NOFOLLOW"):
        raise ValueError("当前系统不支持安全读取文档")

    flags = os.O_RDONLY | os.O_NOFOLLOW
    flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as document:
            metadata = os.fstat(document.fileno())
            if not stat.S_ISREG(metadata.st_mode):
                raise ValueError("文档必须是普通文件")
            if metadata.st_size > _MAX_DOCUMENT_BYTES:
                raise ValueError("文档超过 64 KiB 限制")
            raw = document.read(_MAX_DOCUMENT_BYTES + 1)
    except ValueError:
        raise
    except OSError as exc:
        raise ValueError("无法安全读取文档") from exc

    if len(raw) > _MAX_DOCUMENT_BYTES:
        raise ValueError("文档超过 64 KiB 限制")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("文档不是有效 UTF-8") from exc


def _route(root, args):
    (query,) = _args(args, 1)
    catalog = _catalog()
    try:
        result = catalog.route(root, query)
    except (OSError, RuntimeError) as exc:
        raise ValueError("技能路由查询失败") from exc
    result["matches"] = result.get("matches", [])[:3]
    return result


def _skill(root, args):
    query, skill_id = _args(args, 2)
    catalog = _catalog()
    try:
        result = catalog.route(root, query)
    except (OSError, RuntimeError) as exc:
        raise ValueError("技能路由查询失败") from exc
    if not any(item.get("id") == skill_id for item in result.get("matches", [])[:3]):
        raise ValueError("技能未被当前查询命中")
    item = catalog.skills.get(skill_id)
    if item is None:
        raise ValueError("技能未被当前查询命中")
    body = _read_document(Path(item["path"]))
    return {"id": skill_id, "body": body}


def _rules(root, args):
    if not isinstance(args, list):
        raise ValueError("操作参数无效")
    if not args:
        names = []
        for name in _RULE_NAMES:
            path = root / name
            try:
                metadata = path.lstat()
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise ValueError("无法检查项目规则文件") from exc
            if stat.S_ISREG(metadata.st_mode):
                names.append(name)
        return {"files": names}
    (name,) = _args(args, 1)
    if name not in _RULE_NAMES:
        raise ValueError("仅允许读取项目根 AGENTS.md 或 CLAUDE.md")
    return {"name": name, "body": _read_document(root / name)}


def scope(root: Path, action: str, args: list[str]) -> dict:
    """Return local workspace data without executing indexed documents."""
    if not isinstance(root, Path) or not root.is_absolute():
        raise ValueError("工作空间根目录必须是绝对路径")
    if action == "info":
        _args(args, 0)
        return _info(root)
    if action == "route":
        return _route(root, args)
    if action == "skill":
        return _skill(root, args)
    if action == "rules":
        return _rules(root, args)
    raise ValueError("未知操作")
