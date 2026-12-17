"""Opt-in GPU admission check. Never allocate memory or change GPU settings."""
import json
import subprocess
import sys
import time


def snapshot():
    try:
        p = subprocess.run(['nvidia-smi', '--query-gpu=index,memory.free,memory.total',
                            '--format=csv,noheader,nounits'], capture_output=True,
                           text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f'无法读取显存：{exc}') from exc
    if p.returncode:
        raise ValueError(f'显存查询失败，nvidia-smi 退出码 {p.returncode}')
    cards = []
    for line in p.stdout.strip().splitlines():
        parts = [s.strip() for s in line.split(',')]
        if len(parts) != 3 or not all(s.isdecimal() for s in parts):
            raise ValueError('显存查询返回格式无效')
        index, free, total = map(int, parts)
        if not 0 <= free <= total or not total:
            raise ValueError('显存数值无效')
        cards.append(dict(index=index, free_mib=free, total_mib=total))
    if not cards:
        raise ValueError('未检测到 GPU')
    return cards


def show(as_json):
    cards = snapshot()
    if as_json:
        print(json.dumps(cards))
    else:
        for card in cards:
            print("GPU {index} 空闲 {free_mib} / {total_mib} MiB".format(**card))


def options(parser):
    parser.add_argument('--gpu-free-mib', type=int, help='单卡，持有 gpu 锁后检查最低空闲显存')
    parser.add_argument('--gpu-wait', type=int, default=0, help='获得资源锁后最多等显存的秒数，默认只查一次')


def configure(args):
    if args.gpu_free_mib is None:
        if args.gpu_wait:
            raise ValueError('--gpu-wait 需要 --gpu-free-mib')
        return
    if args.gpu_free_mib <= 0 or args.gpu_wait < 0:
        raise ValueError('显存需求须为正整数，等待时间不能为负')
    if args.command != 'job-exec':
        if any(s.startswith('gpu:') for s in args.lock):
            raise ValueError('显存检查使用全局 gpu 名额，不能覆盖 gpu:N')
        if 'gpu' not in args.lock:
            args.lock.append('gpu')


def wait_for_memory(minimum, wait, log=sys.stderr):
    if minimum is None:
        return
    deadline = time.monotonic() + wait
    while True:
        cards = snapshot()
        if len(cards) != 1:
            raise ValueError('显存准入只支持单卡环境，未启动命令')
        card = cards[0]
        free = card['free_mib']
        print(f"GPU {card['index']} 当前空闲 {free} MiB，要求 {minimum} MiB", file=log, flush=True)
        if free >= minimum:
            return
        left = deadline - time.monotonic()
        if left <= 0 or minimum > card['total_mib']:
            raise ValueError('空闲显存不足，未启动命令')
        time.sleep(min(5, left))
