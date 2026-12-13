#!/usr/bin/env python3
"""Turn this machine's Magpie usage into the profile's token-burn card.

Reads `magpie usage --csv all`, adds up every token Magpie has recorded (input,
output, cache reads, cache writes), then writes:

  data/token-burn.json          the snapshot, so the numbers can be checked later
  img/token-burn-dark.svg       the card for GitHub's dark theme
  img/token-burn-light.svg      the card for GitHub's light theme
  README.md                     the block between the token-burn markers

Everything stays on this machine until you ask for a push. No raw request row is
written, and no usage data leaves the computer.

    python3 scripts/token-burn.py            # refresh the files
    python3 scripts/token-burn.py --check    # say what would change, write nothing
    python3 scripts/token-burn.py --push     # refresh, then commit and push
    python3 scripts/token-burn.py --install-schedule 09:30   # do that every day
"""

import argparse
import collections
import csv
import io
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data' / 'token-burn.json'
CARDS = {'dark': ROOT / 'img' / 'token-burn-dark.svg',
         'light': ROOT / 'img' / 'token-burn-light.svg'}
README = ROOT / 'README.md'

ZONE = 'Asia/Jakarta'
DAYS_SHOWN = 30
START = '<!-- token-burn:start -->'
END = '<!-- token-burn:end -->'

# The same rule the portfolio uses: skip local rejections and Magpie's own probes,
# so a number here and a number there never disagree.
SKIP_SOURCES = {'probe', 'mcp', 'search'}
TOKEN_COLUMNS = {
    'input_tokens': 'input',
    'output_tokens': 'output',
    'cache_read_tokens': 'cached',
    'cache_write_tokens': 'cached',
}
REQUIRED = {'time', 'source', 'rejected', 'agent', 'model', 'requested_model',
            'cost_usd', 'status', *TOKEN_COLUMNS}


# ---------------------------------------------------------------- collecting

def collect(stream, now):
    """Add up an eligible Magpie usage CSV into one snapshot."""
    rows = csv.DictReader(stream, strict=True)
    fields = rows.fieldnames or []
    if not fields:
        raise SystemExit('Magpie returned no usage rows.')
    if not REQUIRED.issubset(fields) or len(fields) != len(set(fields)):
        raise SystemExit('Missing or invalid Magpie CSV columns.')

    today = now.date()
    daily = {today - timedelta(days=DAYS_SHOWN - 1 - i): 0 for i in range(DAYS_SHOWN)}
    totals = collections.Counter()
    agents = collections.Counter()
    models = collections.Counter()
    calls = unpriced = 0
    cost = 0.0
    first = last = None

    for row in rows:
        if None in row or None in row.values() or row['rejected'] not in ('true', 'false'):
            raise SystemExit('Malformed Magpie usage row.')
        if row['rejected'] == 'true' or row['source'] in SKIP_SOURCES:
            continue

        spent = 0
        for column, key in TOKEN_COLUMNS.items():
            if not re.fullmatch(r'[0-9]{1,16}', row[column]):
                raise SystemExit('Missing or invalid Magpie token count.')
            value = int(row[column])
            totals[key] += value
            spent += value

        calls += 1
        if row['cost_usd']:
            cost += float(row['cost_usd'])
        else:
            unpriced += 1

        moment = datetime.fromisoformat(row['time'].replace('Z', '+00:00'))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=now.tzinfo)
        day = moment.astimezone(now.tzinfo).date()
        first = day if first is None or day < first else first
        last = day if last is None or day > last else last
        if day in daily:
            daily[day] += spent

        agents[row['agent']] += spent
        models[(row['model'] or row['requested_model']).split(' @ ')[0]] += spent

    if not calls or first is None:
        raise SystemExit('No eligible Magpie usage to show.')

    total = totals['input'] + totals['output'] + totals['cached']
    return {
        'asOf': now.isoformat(timespec='seconds'),
        'since': first.isoformat(),
        'until': last.isoformat(),
        'total': total,
        'input': totals['input'],
        'output': totals['output'],
        'cached': totals['cached'],
        'calls': calls,
        'costUsd': round(cost, 2),
        'unpricedCalls': unpriced,
        'days': [{'date': day.isoformat(), 'tokens': tokens}
                 for day, tokens in sorted(daily.items())],
        'agents': [{'name': name, 'tokens': tokens} for name, tokens in agents.most_common(3)],
        'models': [{'name': name, 'tokens': tokens} for name, tokens in models.most_common(1)],
    }


def read_usage():
    zone = ZoneInfo(ZONE)
    with subprocess.Popen(['magpie', 'usage', '--csv', 'all'],
                          env={**os.environ, 'TZ': zone.key},
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            with io.TextIOWrapper(process.stdout, encoding='utf-8', newline='') as stream:
                return collect(stream, datetime.now(zone))
        finally:
            if process.wait() != 0:
                raise SystemExit('Magpie usage command failed.') from None


# ---------------------------------------------------------------- formatting

def compact(value):
    if value >= 1_000_000_000:
        return f'{value / 1_000_000_000:.2f}B'
    if value >= 1_000_000:
        return f'{value / 1_000_000:.2f}M'
    if value >= 1_000:
        return f'{value / 1_000:.1f}K'
    return str(value)


def money(value):
    return f'${value:,.0f}' if value >= 1_000 else f'${value:,.2f}'


def escape(text):
    return str(text).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def day_of(date):
    return datetime.fromisoformat(f'{date}T00:00:00+07:00')


# ---------------------------------------------------------------- the card

PALETTES = {
    'dark': {'card': '#0d1117', 'edge': '#30363d', 'text': '#e6edf3', 'soft': '#9198a1',
             'faint': '#30363d', 'bar': '#3d7dff', 'barBright': '#7cb0ff', 'hot': '#7ee787'},
    'light': {'card': '#ffffff', 'edge': '#d1d9e0', 'text': '#1f2328', 'soft': '#59636e',
              'faint': '#e4e8ee', 'bar': '#2f6fed', 'barBright': '#4b8bf5', 'hot': '#1a7f37'},
}

WIDTH, HEIGHT = 800, 250
PAD = 30
PLOT_LEFT, PLOT_RIGHT = 428, WIDTH - PAD
PLOT_TOP, PLOT_BASE = 118, 176


def bars(days, palette):
    """The 30-day bars: a quiet sparkline of the burn, newest last."""
    peak = max(1, max(day['tokens'] for day in days))
    slot = (PLOT_RIGHT - PLOT_LEFT) / len(days)
    width = min(8.0, slot - 4.0)
    parts = []
    for index, day in enumerate(days):
        share = day['tokens'] / peak
        height = max(2.0, round(share * (PLOT_BASE - PLOT_TOP), 1))
        x = PLOT_LEFT + index * slot + (slot - width) / 2
        newest = index >= len(days) - 4
        parts.append(
            f'<rect x="{x:.1f}" y="{PLOT_BASE - height:.1f}" width="{width:.1f}" '
            f'height="{height:.1f}" rx="2" fill="{"url(#hot)" if newest else "url(#cool)"}"/>'
        )
    return '\n      '.join(parts)


def card(data, palette):
    updated = datetime.fromisoformat(data['asOf'])
    days = data['days']
    last30 = sum(day['tokens'] for day in days)
    share_of_total = last30 / data['total'] * 100 if data['total'] else 0
    peak = max(days, key=lambda day: day['tokens'])
    agents = ' · '.join(f'{escape(entry["name"])} {entry["tokens"] / data["total"] * 100:.0f}%'
                        for entry in data['agents'])
    top_model = escape(data['models'][0]['name']) if data['models'] else '-'
    since = day_of(data['since']).strftime('%b %Y')
    stamp = updated.strftime('%d %b %Y, %H:%M').replace(' 0', ' ') + ' WIB, +07'

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}"
     viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-labelledby="burnTitle burnDesc">
  <title id="burnTitle">{data['total']:,} tokens burned through Magpie</title>
  <desc id="burnDesc">{compact(data['total'])} tokens since {since}: {compact(data['input'])} read,
    {compact(data['output'])} written, {compact(data['cached'])} served from cache, over
    {data['calls']:,} calls. {compact(last30)} of them in the last {DAYS_SHOWN} days.
    Updated {stamp}.</desc>

  <defs>
    <linearGradient id="cool" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="{palette['bar']}"/>
      <stop offset="1" stop-color="{palette['bar']}" stop-opacity="0.35"/>
    </linearGradient>
    <linearGradient id="hot" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="{palette['barBright']}"/>
      <stop offset="1" stop-color="{palette['bar']}"/>
    </linearGradient>
  </defs>

  <rect x="0.5" y="0.5" width="{WIDTH - 1}" height="{HEIGHT - 1}" rx="14"
        fill="{palette['card']}" stroke="{palette['edge']}"/>

  <g font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif">
    <text x="{PAD}" y="38" font-size="12.5" font-weight="600" fill="{palette['soft']}"
          letter-spacing="1.1">TOKENS BURNED</text>
    <text x="{PAD}" y="56" font-size="12" fill="{palette['soft']}" opacity="0.8">
      every call my agents made through Magpie, since {since}
    </text>

    <text x="{PAD - 2}" y="110" font-size="54" font-weight="700" letter-spacing="-2.2"
          fill="{palette['text']}">{compact(data['total'])}</text>
    <text x="{PAD + 6 + 26.5 * len(compact(data['total']))}" y="108" font-size="17"
          fill="{palette['soft']}">tokens</text>

    <g font-size="12.5">
      <text x="{PAD}" y="142" fill="{palette['soft']}">read</text>
      <text x="{PAD + 34}" y="142" fill="{palette['text']}" font-weight="600">{compact(data['input'])}</text>
      <text x="{PAD + 104}" y="142" fill="{palette['soft']}">written</text>
      <text x="{PAD + 166}" y="142" fill="{palette['text']}" font-weight="600">{compact(data['output'])}</text>
      <text x="{PAD + 236}" y="142" fill="{palette['soft']}">cached</text>
      <text x="{PAD + 292}" y="142" fill="{palette['hot']}" font-weight="600">{compact(data['cached'])}</text>
    </g>

    <text x="{PLOT_RIGHT}" y="96" font-size="12.5" text-anchor="end" fill="{palette['soft']}">
      last {DAYS_SHOWN} days <tspan fill="{palette['text']}" font-weight="600">{compact(last30)}</tspan>
    </text>
    <text x="{PLOT_RIGHT}" y="112" font-size="11" text-anchor="end" fill="{palette['soft']}" opacity="0.8">
      {share_of_total:.0f}% of everything · peak {compact(peak['tokens'])} on {day_of(peak['date']).strftime('%d %b')}
    </text>

    {bars(days, palette)}

    <text x="{PLOT_LEFT}" y="{PLOT_BASE + 20}" font-size="11" fill="{palette['soft']}" opacity="0.75">
      {day_of(days[0]['date']).strftime('%d %b')}
    </text>
    <text x="{PLOT_RIGHT}" y="{PLOT_BASE + 20}" font-size="11" text-anchor="end"
          fill="{palette['soft']}" opacity="0.75">today</text>

    <line x1="{PAD}" y1="{HEIGHT - 46}" x2="{WIDTH - PAD}" y2="{HEIGHT - 46}"
          stroke="{palette['faint']}"/>

    <text x="{PAD}" y="{HEIGHT - 26}" font-size="12" fill="{palette['soft']}">
      {data['calls']:,} calls · {agents}
    </text>
    <text x="{PAD}" y="{HEIGHT - 9}" font-size="11" fill="{palette['soft']}" opacity="0.7">
      main model {top_model} · refreshed {stamp}
    </text>
  </g>
</svg>
'''


# ---------------------------------------------------------------- the README

def readme_block(data):
    since = day_of(data['since']).strftime('%b %Y')
    updated = datetime.fromisoformat(data['asOf']).strftime('%d %b %Y')
    last30 = sum(day['tokens'] for day in data['days'])
    return f'''{START}
### The tokens behind the code

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/token-burn-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="img/token-burn-light.svg">
  <img src="img/token-burn-dark.svg" width="{WIDTH}" height="{HEIGHT}"
       alt="{compact(data['total'])} tokens burned through Magpie since {since}, {compact(last30)} of them in the last {DAYS_SHOWN} days">
</picture>

Since {since} my agents have pushed **{compact(data['total'])} tokens** through
[Magpie](https://usemagpie.ai): `{compact(data['input'])}` read, `{compact(data['output'])}` written,
`{compact(data['cached'])}` served from cache, across **{data['calls']:,} calls** —
`{compact(last30)}` in the last {DAYS_SHOWN} days. That is roughly the API list price of
**{money(data['costUsd'])}**, counted on the machine that made the calls.
Last refresh: {updated}.
{END}'''


def update_readme(block):
    text = README.read_text(encoding='utf-8')
    if START in text and END in text:
        head, rest = text.split(START, 1)
        _, tail = rest.split(END, 1)
        return head.rstrip('\n') + '\n\n' + block + tail
    return text.rstrip('\n') + '\n\n' + block + '\n'


# ---------------------------------------------------------------- writing

def write(path, content, check):
    text = content if isinstance(content, str) else json.dumps(content, indent=2) + '\n'
    old = path.read_text(encoding='utf-8') if path.exists() else None
    if old == text:
        return False
    if not check:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = NamedTemporaryFile('w', dir=path.parent, encoding='utf-8', delete=False)
        temporary = Path(handle.name)
        try:
            with handle:
                handle.write(text)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return True


def commit(changed):
    if not changed:
        return
    files = [str(path.relative_to(ROOT)) for path in changed]
    subprocess.run(['git', '-C', str(ROOT), 'add', '--', *files], check=True)
    summary = 'Update the token burn card'
    subprocess.run(['git', '-C', str(ROOT), 'commit', '-q', '-m', summary], check=True)
    subprocess.run(['git', '-C', str(ROOT), 'push', '-q'], check=True)
    print(f'pushed {len(files)} file(s): {", ".join(files)}')


# ---------------------------------------------------------------- scheduling

LABEL = 'ai.magpie.token-burn'
PLIST = Path.home() / 'Library' / 'LaunchAgents' / f'{LABEL}.plist'


def plist(hour, minute, folder):
    """A launchd job that refreshes and pushes the card once a day."""
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{sys.executable}</string>
    <string>{folder / 'scripts' / 'token-burn.py'}</string>
    <string>--push</string>
  </array>
  <key>WorkingDirectory</key><string>{folder}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>{Path.home() / '.local' / 'bin'}:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>TZ</key><string>{ZONE}</string>
  </dict>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>{hour}</integer><key>Minute</key><integer>{minute}</integer></dict>
  <key>StandardOutPath</key><string>{Path.home() / 'Library' / 'Logs' / 'magpie' / 'token-burn.log'}</string>
  <key>StandardErrorPath</key><string>{Path.home() / 'Library' / 'Logs' / 'magpie' / 'token-burn.log'}</string>
  <key>RunAtLoad</key><false/>
</dict>
</plist>
'''


def install_schedule(hour, minute, dry):
    content = plist(hour, minute, ROOT)
    if dry:
        print(content)
        return
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_text(content, encoding='utf-8')
    (Path.home() / 'Library' / 'Logs' / 'magpie').mkdir(parents=True, exist_ok=True)
    subprocess.run(['launchctl', 'unload', str(PLIST)], capture_output=True)
    subprocess.run(['launchctl', 'load', str(PLIST)], check=True)
    print(f'installed {PLIST}: refresh and push every day at {hour:02d}:{minute:02d}')
    print(f'stop it with: launchctl unload {PLIST} && rm {PLIST}')


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--check', action='store_true',
                        help='report what would change, write nothing')
    parser.add_argument('--push', action='store_true',
                        help='commit and push the refreshed files')
    parser.add_argument('--install-schedule', nargs='?', const='09:30', metavar='HH:MM',
                        help='refresh and push every day at HH:MM (launchd), default 09:30')
    parser.add_argument('--uninstall-schedule', action='store_true',
                        help='remove that daily job')
    args = parser.parse_args()

    if args.uninstall_schedule:
        subprocess.run(['launchctl', 'unload', str(PLIST)], capture_output=True)
        PLIST.unlink(missing_ok=True)
        print(f'removed {PLIST}')
        return 0
    if args.install_schedule:
        hour, _, minute = args.install_schedule.partition(':')
        install_schedule(int(hour), int(minute or 0), args.check)
        return 0


    data = read_usage()
    wanted = {
        DATA: data,
        CARDS['dark']: card(data, PALETTES['dark']),
        CARDS['light']: card(data, PALETTES['light']),
        README: update_readme(readme_block(data)),
    }
    changed = [path for path, content in wanted.items() if write(path, content, args.check)]

    print(f"{compact(data['total'])} tokens · {data['calls']:,} calls · {money(data['costUsd'])}"
          f" · {data['since']} → {data['until']}")
    for path in wanted:
        print(f'{"changed" if path in changed else "unchanged":>9}  {path.relative_to(ROOT)}')

    if args.push and not args.check:
        commit(changed)
    elif changed and not args.check:
        print('not pushed: run with --push to commit and push')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except ZoneInfoNotFoundError:
        raise SystemExit('Asia/Jakarta time zone data is unavailable.') from None
    except (csv.Error, ValueError, OverflowError):
        raise SystemExit('Malformed Magpie usage data.') from None
    except OSError as error:
        raise SystemExit(f'Cannot run Magpie or write the card: {error}') from None
