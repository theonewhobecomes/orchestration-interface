#!/usr/bin/env python3
"""Bounded, opt-in live Codex concurrency probe. Never imported by the app."""

import argparse
import concurrent.futures
import json
import os
import queue
import statistics
import subprocess
import threading
import time
from pathlib import Path
from typing import Any


def host_sample(pid: int, output: Path) -> dict[str, Any]:
    """Observe host pressure and the owned server process without inspecting peers."""
    memory = {}
    for line in Path('/proc/meminfo').read_text().splitlines():
        key, value = line.split(':', 1)
        if key in ('MemAvailable', 'SwapFree'):
            memory[key] = int(value.split()[0]) * 1024
    cpu = [int(v) for v in Path('/proc/stat').read_text().splitlines()[0].split()[1:9]]
    network = {}
    for line in Path('/proc/net/dev').read_text().splitlines()[2:]:
        name, data = line.split(':')
        name = name.strip()
        if name != 'lo' and not name.startswith(('veth', 'br-', 'docker')):
            fields = data.split()
            network[name] = {'rx': int(fields[0]), 'tx': int(fields[8])}
    disk = os.statvfs(output)
    sample = {'t': time.monotonic(), **memory, 'host_cpu': cpu, 'network': network,
              'load': os.getloadavg(), 'available_bytes': disk.f_bavail * disk.f_frsize}
    try:
        status = Path(f'/proc/{pid}/status').read_text()
        sample['server_rss'] = next(
            int(x.split()[1]) * 1024
            for x in status.splitlines() if x.startswith('VmRSS:'))
        stat = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        sample['server_cpu_seconds'] = (int(stat[11]) + int(stat[12])) / os.sysconf('SC_CLK_TCK')
        io = dict(line.split(': ') for line in Path(f'/proc/{pid}/io').read_text().splitlines())
        sample['server_io'] = {k: int(io[k]) for k in ('read_bytes', 'write_bytes')}
    except (OSError, StopIteration):
        pass
    return sample


class Probe:
    """Own one disposable server and only the benchmark threads it creates."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.start_time = time.monotonic()
        self.lock = threading.RLock()
        self.write_lock = threading.Lock()
        self.pending: dict[int, queue.Queue] = {}
        self.serial = 0
        self.states: dict[str, dict] = {}
        self.roots: list[str] = []
        self.samples: list[dict] = []
        self.errors: list[dict] = []
        self.stop_sampling = threading.Event()
        self.events = (args.output / 'events.jsonl').open('w')
        argv = [args.codex, 'app-server', '--listen', 'stdio://']
        config = {'agents.enabled': args.children > 0,
                  'agents.max_concurrent_threads_per_session': args.cap,
                  'agents.default_subagent_model': args.model,
                  'agents.default_subagent_reasoning_effort': 'low',
                  'features.shell_tool': False, 'features.apps': False,
                  'features.plugins': False, 'features.memories': False,
                  'skills.bundled.enabled': False, 'skills.include_instructions': False,
                  'model_reasoning_effort': 'low', 'service_tier': 'default'}
        for key, value in config.items():
            argv += ['-c', key + '=' + json.dumps(value)]
        with (args.output / 'server.stderr.log').open('w') as stderr:
            self.process = subprocess.Popen(
                argv, cwd=args.workspace, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=stderr, text=True, bufsize=1)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.sampler = threading.Thread(target=self._sample, daemon=True)
        self.sampler.start()
        try:
            self.request('initialize', {
                'clientInfo': {'name': 'oi_concurrency_probe', 'version': '0.1.0'}})
            self.send({'method': 'initialized'})
        except Exception:
            self.close()
            raise

    def send(self, value: dict) -> None:
        with self.write_lock:
            self.process.stdin.write(json.dumps(value) + '\n')
            self.process.stdin.flush()

    def request(self, method: str, params: dict, timeout: float = 30) -> dict:
        """Make a correlated protocol call; errors remain evidence."""
        with self.lock:
            self.serial += 1
            key = self.serial
            receiver: queue.Queue = queue.Queue()
            self.pending[key] = receiver
        try:
            self.send({'id': key, 'method': method, 'params': params})
            result = receiver.get(timeout=timeout)
            if 'error' in result:
                raise RuntimeError(json.dumps(result['error']))
            return result.get('result', {})
        finally:
            with self.lock:
                self.pending.pop(key, None)

    def _state(self, thread_id: str) -> dict:
        return self.states.setdefault(thread_id, {'thread_id': thread_id, 'start': None,
            'first_delta': None, 'last_delta': None, 'end': None, 'status': None,
            'text': '', 'usage': None, 'turn_id': None, 'collaboration': []})

    def _read(self) -> None:
        try:
            for line in self.process.stdout:
                message = json.loads(line)
                if 'id' in message and 'method' not in message:
                    with self.lock:
                        target = self.pending.get(message['id'])
                    if target:
                        target.put(message)
                    continue
                if 'id' in message:
                    self.send({'id': message['id'], 'error': {
                        'code': -32601,
                        'message': 'No external actions authorized in this benchmark'}})
                    continue
                method, params = message.get('method', ''), message.get('params', {})
                now = time.monotonic()
                thread_id = params.get('threadId')
                item = params.get('item', {})
                is_item = method in ('item/started', 'item/completed')
                selected = method in (
                    'turn/started', 'turn/completed', 'thread/started',
                    'thread/tokenUsage/updated', 'error') or (
                        is_item and item.get('type') != 'reasoning')
                if selected:
                    event = {'t': now, 'method': method, 'params': params}
                    self.events.write(json.dumps(event) + '\n')
                    self.events.flush()
                with self.lock:
                    if method == 'thread/started':
                        child = params.get('thread', {}).get('id')
                        if child:
                            self._state(child)['metadata'] = params['thread']
                    if not thread_id:
                        continue
                    state = self._state(thread_id)
                    if item.get('type') == 'subAgentActivity' and item.get('kind') == 'started':
                        child = self._state(item['agentThreadId'])
                        child.update({'parent_thread_id': thread_id,
                                      'model': item.get('model'),
                                      'reasoning_effort': item.get('reasoningEffort'),
                                      'agent_path': item.get('agentPath')})
                    if method == 'turn/started':
                        state['start'] = now
                        state['turn_id'] = params['turn']['id']
                    elif method == 'item/agentMessage/delta':
                        state['first_delta'] = state['first_delta'] or now
                        state['last_delta'] = now
                        state['text'] = (state['text'] + params.get('delta', ''))[:60000]
                    elif method == 'turn/completed':
                        state['end'] = now
                        state['status'] = params['turn'].get('status')
                        state['error'] = params['turn'].get('error')
                    elif method == 'thread/tokenUsage/updated':
                        state['usage'] = params.get('tokenUsage')
                    elif is_item and 'collab' in item.get('type', '').lower():
                        state['collaboration'].append({'t': now, 'method': method, 'item': item})
                    elif method == 'error':
                        self.errors.append({'t': now, 'params': params})
        except Exception as exc:
            self.errors.append({'reader_error': str(exc)})

    def _sample(self) -> None:
        while not self.stop_sampling.is_set():
            self.samples.append(host_sample(self.process.pid, self.args.output))
            self.stop_sampling.wait(.5)

    def quota(self) -> dict:
        """Read usage metadata without exporting identity or authentication."""
        try:
            result = self.request('account/rateLimits/read', {})
            return {key: result.get(key) for key in (
                'rateLimits', 'rateLimitsByLimitId', 'ordinaryUsageAllowed')}
        except Exception as exc:
            return {'error': str(exc)}

    def start(self, index: int, barrier: threading.Barrier) -> str:
        """Prepare a root, then release all turns together."""
        instruction = (
            'This is an authorized, bounded concurrency benchmark. '
            'Do no file, shell, browser, network-tool, app, desktop, or repository work. '
            'Do not read private data. Use only the supplied synthetic prompt '
            'and explicitly requested native subagent coordination. '
            'Children must not delegate. Never pretend a child ran. '
            'Do not spawn more than the prompt requests. Stop on any resource-limit error.')
        result = self.request('thread/start', {'model': self.args.model,
            'cwd': str(self.args.workspace), 'approvalPolicy': 'never', 'sandbox': 'read-only',
            'ephemeral': True, 'serviceTier': 'default', 'developerInstructions': instruction})
        thread_id = result['thread']['id']
        with self.lock:
            self.roots.append(thread_id)
            self._state(thread_id)['index'] = index
            self._state(thread_id)['metadata'] = result['thread']
        barrier.wait(timeout=60)
        child_prompt = (
            'Without using any tools or delegating, '
            f'output exactly {self.args.lines} numbered lines. '
            'Each line must contain its number and the sentence '
            '"A bounded worker returns a verifiable result." '
            'Output no introduction or conclusion.')
        if self.args.children:
            prompt = (
                f'BENCHMARK root {index}. '
                'The user explicitly requests a native subagent concurrency test. '
                f'Attempt to start exactly {self.args.children} native subagents '
                'with the actual spawn-agent tool, '
                f'all using {self.args.model} with low reasoning effort and fresh contexts. '
                'Start all of them before waiting for results, '
                'and do not close or replace children during spawning. '
                'Each child must receive this task: ' + child_prompt + ' '
                'If a spawn is rejected by a capacity limit, record the exact error, '
                'stop spawning and wait for existing children. '
                'Once all started children finish, return a brief JSON object '
                'with requested, spawned, completed, and error. '
                'Do not perform any other work. Do not claim unobserved results.')
        else:
            prompt = f'BENCHMARK root {index}. ' + child_prompt
        with self.lock:
            self._state(thread_id)['requested'] = time.monotonic()
        response = self.request('turn/start', {
            'threadId': thread_id, 'input': [{'type': 'text', 'text': prompt}],
            'effort': 'low', 'serviceTier': 'default'})
        with self.lock:
            self._state(thread_id)['turn_id'] = response['turn']['id']
        return thread_id

    def run(self) -> dict:
        """Run one finite batch and stop only its owned threads afterward."""
        before = self.quota()
        barrier = threading.Barrier(self.args.sessions)
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.args.sessions) as pool:
            futures = [pool.submit(self.start, i, barrier) for i in range(self.args.sessions)]
            for future in concurrent.futures.as_completed(futures):
                try:
                    future.result()
                except Exception as exc:
                    barrier.abort()
                    self.errors.append({'start_error': str(exc)})
        deadline = time.monotonic() + self.args.timeout
        abort = None
        while time.monotonic() < deadline:
            with self.lock:
                finished = all(self.states[t]['end'] is not None for t in self.roots)
            if finished:
                break
            latest = self.samples[-1]
            if latest['MemAvailable'] < 12 * 1024**3 or latest['available_bytes'] < 200 * 1024**3:
                abort = 'Host memory or free-space floor reached'
                break
            time.sleep(.2)
        else:
            abort = 'Batch deadline reached'
        with self.lock:
            active = [(tid, s['turn_id']) for tid, s in self.states.items()
                      if s['turn_id'] and not s['end']]
        for tid, turn in active:
            try:
                self.request('turn/interrupt', {'threadId': tid, 'turnId': turn}, timeout=5)
            except Exception as exc:
                self.errors.append({'interrupt_error': str(exc), 'thread': tid})
        if active:
            time.sleep(1)
        # Child metadata verifies the model and ephemeral state independently
        # of whatever the parent claims in its final answer.
        with self.lock:
            children = [tid for tid in self.states if tid not in self.roots]
        for tid in children:
            try:
                child = self.request('thread/read', {
                    'threadId': tid, 'includeTurns': False}, timeout=5)
                with self.lock:
                    self.states[tid]['metadata'] = child['thread']
            except Exception as exc:
                self.errors.append({'child_metadata_error': str(exc), 'thread': tid})
        after = self.quota()
        with self.lock:
            states = json.loads(json.dumps(self.states))
        results = {'model': self.args.model, 'effort': 'low', 'service_tier': 'default',
                   'requested_sessions': self.args.sessions,
                   'requested_children_each': self.args.children,
                   'lines_per_worker': self.args.lines,
                   'configured_child_cap': self.args.cap, 'roots': self.roots, 'states': states,
                   'errors': self.errors, 'abort': abort,
                   'quota_before': before, 'quota_after': after,
                   'duration_seconds': time.monotonic() - self.start_time, 'samples': self.samples}
        (self.args.output / 'result.json').write_text(json.dumps(results, indent=2))
        roots = [states[t] for t in self.roots]
        latency = [s['end'] - s['requested'] for s in roots if s['end'] and s.get('requested')]
        first = [s['first_delta'] - s['requested'] for s in roots
                 if s['first_delta'] and s.get('requested')]
        peak_rss = max(s.get('server_rss', 0) for s in self.samples) / 1024**2
        summary = {'roots': len(roots),
                   'completed_roots': sum(s['status'] == 'completed' for s in roots),
                   'observed_thread_count': len(states), 'abort': abort, 'errors': self.errors,
                   'median_seconds': statistics.median(latency) if latency else None,
                   'median_first_text_seconds': statistics.median(first) if first else None,
                   'peak_server_rss_mib': peak_rss,
                   'result': str(self.args.output / 'result.json')}
        print(json.dumps(summary), flush=True)
        return results

    def close(self) -> None:
        """Close the disposable owned server; never signal another session."""
        try:
            self.process.stdin.close()
            self.process.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.stop_sampling.set()
        self.sampler.join(timeout=2)
        self.reader.join(timeout=2)
        self.events.close()


def main() -> int:
    """Require explicit workspace/output and enforce an upper bound for each run."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--codex', required=True)
    parser.add_argument('--model', default='gpt-6-luna')
    parser.add_argument('--sessions', type=int, default=1)
    parser.add_argument('--children', type=int, default=0)
    parser.add_argument('--cap', type=int, default=3)
    parser.add_argument('--lines', type=int, default=32)
    parser.add_argument('--timeout', type=int, default=90)
    args = parser.parse_args()
    if not (1 <= args.sessions <= 32 and 0 <= args.children <= 16 and 1 <= args.cap <= 16):
        parser.error('Bounds: 1–32 sessions, 0–16 children, cap 1–16')
    if args.sessions * (args.children + 1) > 64:
        parser.error('At most 64 requested total identities per batch')
    if not (1 <= args.lines <= 128 and 1 <= args.timeout <= 300):
        parser.error('Bounds: 1–128 output lines per worker, timeout 1–300 seconds')
    if not args.workspace.is_dir():
        parser.error('Workspace must exist')
    os.umask(0o077)
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    probe = Probe(args)
    try:
        result = probe.run()
    finally:
        probe.close()
    successful = (not result['abort'] and not result['errors']
                  and len(result['roots']) == args.sessions
                  and all(result['states'][tid]['status'] == 'completed'
                          for tid in result['roots']))
    return 0 if successful else 1


if __name__ == '__main__':
    raise SystemExit(main())
