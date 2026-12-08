#!/usr/bin/env python3
"""Run the existing mpv-random-ai launcher and measure memory over video changes."""
import argparse
import csv
import json
import os
from pathlib import Path
import re
import signal
import socket
import struct
import subprocess
import tempfile
import time


def args_parse():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--count', type=int, default=100, help='number of requested skips (default 100)')
    p.add_argument('--seconds', type=float, default=3, help='minimum playback time before measurement (default 3)')
    p.add_argument('--launcher', type=Path, required=True, help='path to the mpv-random-ai launcher')
    p.add_argument('--rtx-hdr', action='store_true', help='enable TrueHDR as well as the launcher default VSR')
    p.add_argument('--dir', type=Path, help='optional video directory')
    p.add_argument('--timeout', type=float, default=45, help='maximum wait for a measurable video')
    a = p.parse_args()
    if a.count < 1 or a.seconds <= 0 or a.timeout <= a.seconds:
        p.error('count >= 1 and 0 < seconds < timeout required')
    return a


class IPC:
    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(4)
        try:
            self.sock.connect(str(path))
        except BaseException:
            self.sock.close()
            raise
        self.pid = struct.unpack('3i', self.sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]
        self.buf = b''
        self.req = 0
        self.generation = 0
        self.ended = False

    def command(self, *command):
        self.req += 1
        req = self.req
        self.sock.sendall((json.dumps({'command': command, 'request_id': req}) + '\n').encode())
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            while b'\n' not in self.buf:
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise EOFError('mpv IPC closed')
                self.buf += chunk
            line, self.buf = self.buf.split(b'\n', 1)
            m = json.loads(line)
            if m.get('event') == 'start-file':
                self.generation += 1
                self.ended = False
            elif m.get('event') == 'end-file':
                self.ended = True
            if m.get('request_id') == req:
                return m
        raise TimeoutError('no matching IPC reply')

    def get(self, name):
        m = self.command('get_property', name)
        return m.get('data') if m.get('error') == 'success' else None

    def close(self):
        self.sock.close()


HEADER = re.compile(r'^[0-9a-f]+-[0-9a-f]+\s+\S+\s+\S+\s+(\S+)\s+(\d+)\s*(.*)$')
VALUE = re.compile(r'^(Rss|Pss):\s+(\d+)\s+kB')


def memory(pid):
    total = {'Rss': 0, 'Pss': 0}
    ngx = {'Rss': 0, 'Pss': 0}
    inodes = set()
    vsr = set()
    hdr = set()
    active = False
    # One smaps read makes total and NGX measurements internally consistent.
    with open(f'/proc/{pid}/smaps', encoding='utf-8', errors='replace') as f:
        for line in f:
            h = HEADER.match(line)
            if h:
                dev, inode, name = h.groups()
                name = name.lower()
                active = ('memfd:' in name and 'ngx' in name)
                if active:
                    key = (dev, inode)
                    inodes.add(key)
                    if 'vsr' in name:
                        vsr.add(key)
                    if 'truehdr' in name:
                        hdr.add(key)
                continue
            v = VALUE.match(line)
            if v:
                key, value = v.groups()
                total[key] += int(value)
                if active:
                    ngx[key] += int(value)
    return dict(rss_mib=round(total['Rss']/1024, 2), pss_mib=round(total['Pss']/1024, 2),
                ngx_rss_mib=round(ngx['Rss']/1024, 2), ngx_pss_mib=round(ngx['Pss']/1024, 2),
                ngx_inodes=len(inodes), ngx_vsr_inodes=len(vsr), ngx_truehdr_inodes=len(hdr))


def smi(query):
    try:
        return subprocess.check_output(['nvidia-smi', query, '--format=csv,noheader,nounits'],
                                       text=True, stderr=subprocess.DEVNULL, timeout=4).splitlines()
    except (OSError, subprocess.SubprocessError):
        return None


def gpu_memory(pid):
    # compute-apps is NOT an authoritative total for graphics/compute processes.
    rows = smi('--query-compute-apps=pid,used_gpu_memory')
    values = []
    for row in rows or []:
        fields = [s.strip() for s in row.split(',')]
        if len(fields) == 2 and fields[0] == str(pid) and fields[1].isdigit():
            values.append(int(fields[1]))
    gpus = smi('--query-gpu=index,memory.used')
    return {'vram_compute_pid_mib': sum(values) if values else '',
            'vram_gpu_total_by_index_mib': ';'.join(row.strip().replace(', ', ':') for row in gpus or [])}


def run(a):
    source = a.launcher.expanduser().resolve(strict=True)
    code = source.read_text()
    # Insert exactly one argument; fail rather than guess if the launcher changes.
    pattern = r'(?m)^MPV_ARGS=\(\s*$'
    if len(re.findall(pattern, code)) != 1 or 'input-ipc-server' in code:
        raise RuntimeError('Launcher layout changed or already configures IPC; no modifications made.')
    work = Path(tempfile.mkdtemp(prefix='mpv-memory-test-', dir='/tmp'))
    sockpath = work / 'ipc.sock'
    copy = work / 'mpv-random-ai'
    code = re.sub(pattern, lambda m: m.group(0) + '\n  "--input-ipc-server=$MPV_MEMORY_TEST_SOCKET"', code, count=1)
    copy.write_text(code)
    copy.chmod(0o700)
    print(f'Ergebnisse: {work}', flush=True)
    env = os.environ.copy()
    env['MPV_MEMORY_TEST_SOCKET'] = str(sockpath)
    # Keep launcher-generated Lua and playlists in the same private temporary directory.
    env['TMPDIR'] = str(work)
    cmd = ['bash', str(copy), '--rtx-hdr' if a.rtx_hdr else '--no-rtx-hdr', '--no-save-pos']
    if a.dir:
        cmd.append(str(a.dir.expanduser().resolve(strict=True)))
    subprocess.run(['bash', '-n', str(copy)], check=True)
    ipc = None
    proc = None
    samples = []
    skips = 0
    log = work / 'launcher.log'
    csvpath = work / 'memory.csv'
    try:
        with log.open('w') as stream, csvpath.open('w', newline='') as out:
            proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=stream,
                                    stderr=subprocess.STDOUT, start_new_session=True)
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError('Launcher exited before IPC became available; see launcher.log')
                try:
                    ipc = IPC(sockpath)
                    break
                except OSError:
                    time.sleep(.2)
            if ipc is None:
                raise TimeoutError('IPC socket did not become available')
            pid = ipc.pid
            version = ipc.get('mpv-version')
            executable = os.readlink(f'/proc/{pid}/exe')
            print(f'mpv PID {pid}: {version} ({executable})', flush=True)
            (work / 'run.json').write_text(json.dumps({'pid': pid, 'version': version, 'executable': executable,
                'launcher': str(source), 'count': a.count, 'seconds': a.seconds, 'rtx_hdr': a.rtx_hdr,
                'playlist_count': ipc.get('playlist-count')}, indent=2) + '\n')
            fields = ['sample', 'requested_skips', 'playlist_pos', 'elapsed_s', 'time_pos', 'hwdec',
                      'output_format', 'output_width', 'output_height', 'filters', 'rss_mib', 'pss_mib',
                      'ngx_rss_mib', 'ngx_pss_mib', 'ngx_inodes', 'ngx_vsr_inodes', 'ngx_truehdr_inodes',
                      'vram_compute_pid_mib', 'vram_gpu_total_by_index_mib', 'path']
            writer = csv.DictWriter(out, fieldnames=fields)
            writer.writeheader(); out.flush()
            start = time.monotonic()
            last_key = None
            current = None
            current_since = start
            wait_since = start
            while True:
                if proc.poll() is not None:
                    raise RuntimeError('Launcher exited; playlist ended or playback failed')
                pos = ipc.get('playlist-pos')
                path = ipc.get('path')
                tpos = ipc.get('time-pos')
                params = ipc.get('video-out-params')
                key = (pos, path, ipc.generation)
                now = time.monotonic()
                if key != current:
                    current, current_since = key, now
                ready = (isinstance(pos, int) and pos >= 0 and bool(path) and
                         isinstance(tpos, (int, float)) and tpos >= a.seconds and
                         isinstance(params, dict) and bool(params.get('w')) and
                         now-current_since >= a.seconds and not ipc.ended and key != last_key)
                if not ready:
                    if now-wait_since > a.timeout:
                        raise TimeoutError('No new measurable video; check playlist, playback and launcher.log')
                    time.sleep(.25)
                    continue
                hwdec = ipc.get('hwdec-current')
                filters = ipc.get('vf')
                mem = memory(pid)
                gpu = gpu_memory(pid)
                # Avoid assigning a measurement to a clip that ended during sampling.
                check_pos = ipc.get('playlist-pos')
                check_path = ipc.get('path')
                if (check_pos, check_path, ipc.generation) != key or ipc.ended:
                    time.sleep(.15)
                    continue
                row = dict(sample=len(samples), requested_skips=skips, playlist_pos=pos,
                           elapsed_s=round(time.monotonic()-start, 2), time_pos=round(tpos, 2),
                           hwdec=hwdec or '', output_format=params.get('pixelformat', ''),
                           output_width=params.get('w', ''), output_height=params.get('h', ''),
                           filters=json.dumps(filters, ensure_ascii=False, separators=(',', ':')),
                           path=path, **mem, **gpu)
                writer.writerow(row); out.flush(); samples.append(row)
                print(f"{skips:3}/{a.count} | Pos {pos:4} | RSS {mem['rss_mib']:8.2f} | PSS {mem['pss_mib']:8.2f} | NGX PSS {mem['ngx_pss_mib']:7.2f} MiB | NGX Inodes {mem['ngx_inodes']:4} | VRAM compute {gpu['vram_compute_pid_mib'] or '-'} MiB", flush=True)
                last_key = key
                if skips >= a.count:
                    break
                reply = ipc.command('playlist-next', 'force')
                if reply.get('error') != 'success':
                    raise RuntimeError(f'playlist-next failed: {reply}')
                skips += 1
                wait_since = time.monotonic()
            print('Test vollständig.', flush=True)
    finally:
        if ipc:
            try:
                ipc.command('quit')
            except (OSError, EOFError, TimeoutError):
                pass
            ipc.close()
        if proc and proc.poll() is None:
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
        copy.unlink(missing_ok=True)
        sockpath.unlink(missing_ok=True)
        if samples:
            first, last = samples[0], samples[-1]
            print(f'\nMesspunkte: {len(samples)}, angeforderte Skips: {skips}')
            for k in ('rss_mib', 'pss_mib', 'ngx_rss_mib', 'ngx_pss_mib', 'ngx_inodes'):
                delta = last[k] - first[k]
                print(f'{k:20} {first[k]:9.2f} -> {last[k]:9.2f} (Delta {delta:+.2f})')
            print(f'Playlist-Positionen: {first["playlist_pos"]} -> {last["playlist_pos"]}')
        print(f'CSV: {csvpath}\nLog: {log}', flush=True)


if __name__ == '__main__':
    try:
        run(args_parse())
    except KeyboardInterrupt:
        print('\nAbgebrochen; vorhandene Messwerte bleiben erhalten.')
        raise SystemExit(130)
    except (OSError, RuntimeError, EOFError, TimeoutError, ValueError, subprocess.SubprocessError) as exc:
        print(f'Fehler: {exc}', flush=True)
        raise SystemExit(1)
