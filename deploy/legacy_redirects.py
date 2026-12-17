#!/usr/bin/env python3
"""Count the hits of the legacy rewrites in a site's nginx config, to tell which of them can go.

The server block marks the rewrites to watch with two `set` directives. Each rule between them ends processing
(`last`, `break`, `redirect` or `permanent`), so the second `set` runs only when no rule matched, and otherwise the
variable keeps the URI that the rule matched:

    set $legacy_uri $uri;
    rewrite ^/shops.html$ /stores/ permanent;
    ...
    set $legacy_uri "";

A log of their own keeps those requests. The log_format goes at the top of the site's config, which is the http
level. The access_log goes into the server block, and into every location there that has an access_log of its own
(`access_log off` included), because such a location doesn't inherit the server's logs:

    log_format legacy_redirects escape=json '{"time":"$time_iso8601","uri":"$legacy_uri","status":$status,'
        '"location":"$sent_http_location","rewritten":"$uri","referer":"$http_referer",'
        '"ua":"$http_user_agent","ip":"$remote_addr"}';
    access_log /var/log/nginx/www.sewing-world.ru_legacy.jsonl legacy_redirects if=$legacy_uri;

The name doesn't end in .log, so Debian's logrotate for nginx, which keeps 14 days, leaves the file alone. The
playbook's nginx-legacy.logrotate rotates it monthly instead and keeps a year of it.

This script reads the rules from the config, replays each logged URI through them as nginx does, and reports for
each rule its hits, the clients and the pages that link to it. Most hits come from bots, many of them posing as
browsers, so a rule is judged by its humans: hits from a browser's user agent whose referer isn't made up. A referer
is made up when it names one of the config's other host names, which only redirect to the site, or a page of the site
at an old address, which a browser can't have open since it is redirected: one that a rule matches, or that ends in
.html, as no page of the storefront does. The other referers are none (bookmarks, apps, messengers), the site's
current pages, which should link to the new address instead, and other sites.

It also follows each rule to where the visitor ends up, through later rules too, and checks that the target is
there: a file of a location with an alias (/media/), when the script runs where those files are, and the status
of a page in the site's main access logs, when --access-log names them.

Run it on the server, with read access to the logs (the group adm):

    python3 legacy_redirects.py /etc/nginx/sites-available/www.sewing-world.ru.conf \\
        /var/log/nginx/www.sewing-world.ru_legacy.jsonl* \\
        --access-log /var/log/nginx/www.sewing-world.ru_access.log*
"""
import argparse
import gzip
import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from urllib.parse import unquote, urlsplit

MARKER = '$legacy_uri'
FLAGS = ('last', 'break', 'redirect', 'permanent')
REDIRECTS = ('redirect', 'permanent')

# What nginx reads from a config: blanks, a comment, a quoted string, the end of a directive or a brace, a bare word
TOKEN = re.compile(r'''(\s+)|(#[^\n]*)|"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'|([;{}])|((?:[^\s;{}"'\\]|\\.)+)''', re.S)
PUNCTUATION, WORDS = 5, (3, 4, 6)
# nginx turns these escapes into characters and keeps the backslash of any other, such as \d or \.
ESCAPE = re.compile(r'''\\(["'\\tnr])''')
ESCAPED = {'t': '\t', 'n': '\n', 'r': '\r'}
# $1, $name and ${name} in a replacement. nginx takes a single digit after $.
VARIABLE = re.compile(r'\$(?:\{(\w+)\}|([0-9])|([A-Za-z_]\w*))')
# A rough split of clients: crawlers, link checkers and scripts, against browsers
BOT = re.compile(r'bot|crawl|spider|slurp|yandex|google|bing|baidu|semrush|ahrefs|mj12|petal|bytespider|'
                 r'facebookexternalhit|python|curl|wget|http-?client|okhttp|go-http|java/|libwww|headless|scan', re.I)
# The request and status of a line of the main access log, in nginx's combined format or one that starts like it
REQUEST = re.compile(r'"(?:GET|HEAD) (\S+) HTTP/[\d.]+" (\d{3}) ')
# The kinds of referer, with the words of the report. Humans are browsers with a referer of the first three kinds.
REFERERS = {'none': 'none', 'ours': 'our pages', 'other': 'other sites', 'legacy': 'old addresses', 'alias': 'other names'}
MADE_UP = ('legacy', 'alias')


@dataclass
class Rule:
    number: int
    line: int
    pattern: str
    replacement: str
    flag: str
    regex: re.Pattern


@dataclass
class Config:
    rules: list
    # The host names of the config but the site's own, which only redirect to the site
    aliases: set
    # The folders of the locations that serve files: their prefix, e.g. /media/, and the folder
    folders: dict


@dataclass
class Hits:
    count: int = 0
    bots: int = 0
    humans: int = 0
    first: str = ''
    last: str = ''
    addresses: set = field(default_factory=set)
    human_addresses: set = field(default_factory=set)
    weeks: Counter = field(default_factory=Counter)  # humans by ISO week
    statuses: Counter = field(default_factory=Counter)
    uris: Counter = field(default_factory=Counter)
    # The kinds of REFERERS, for all hits and for those of humans
    referer_kinds: Counter = field(default_factory=Counter)
    human_referer_kinds: Counter = field(default_factory=Counter)
    # The referers of the kinds 'ours' and 'other'
    referers: defaultdict = field(default_factory=lambda: defaultdict(Counter))
    # Where the humans end up: a file that is there or not, a page by its path
    files: Counter = field(default_factory=Counter)
    missing_files: Counter = field(default_factory=Counter)
    pages: Counter = field(default_factory=Counter)
    # Hits that nginx sent elsewhere than the replay did, so the replay doesn't read some rule as nginx does
    mismatches: Counter = field(default_factory=Counter)

    def add(self, entry, referer_kind, target):
        self.count += 1
        time, ip, ua = entry.get('time', ''), entry.get('ip', ''), entry.get('ua', '')
        self.first = min(self.first or time, time)
        self.last = max(self.last, time)
        self.addresses.add(ip)
        referer = entry.get('referer', '')
        self.referer_kinds[referer_kind] += 1
        if referer_kind in ('ours', 'other'):
            self.referers[referer_kind][referer] += 1
        self.statuses[entry.get('status')] += 1
        self.uris[entry['uri']] += 1
        if not ua or BOT.search(ua):
            self.bots += 1
        elif referer_kind not in MADE_UP:
            self.humans += 1
            self.human_addresses.add(ip)
            self.human_referer_kinds[referer_kind] += 1
            self.weeks[week(time)] += 1
            if target.kind == 'file':
                (self.files if target.exists else self.missing_files)[entry['uri']] += 1
            elif target.kind == 'page':
                self.pages[target.path] += 1


@dataclass(frozen=True)
class Target:
    path: str
    kind: str  # 'file' of a folder, else 'page'; 'unknown' for a file of a folder this machine doesn't have
    exists: bool = False


def week(time):
    try:
        return datetime.fromisoformat(time).strftime('%G-W%V')
    except ValueError:
        return '?'


def directives(text, path):
    """Yield (line, words, end) for each directive as nginx reads it, where end is ';', '{' or '}'."""
    words, start, line, pos = [], 0, 1, 0
    for m in TOKEN.finditer(text):
        if m.start() != pos:
            break
        pos = m.end()
        if m.lastindex == PUNCTUATION:
            yield start or line, words, m[PUNCTUATION]
            words, start = [], 0
        elif m.lastindex in WORDS:
            words.append(ESCAPE.sub(lambda e: ESCAPED.get(e[1], e[1]), m[m.lastindex]))
            start = start or line
        line += m[0].count('\n')
    if pos != len(text):
        raise SystemExit(f'{path}:{line}: cannot read the config here')


def read_config(path, own_hosts):
    """
    The rewrites between `set $legacy_uri $uri;` and `set $legacy_uri "";` in their order, the other host names and
    the folders of the locations with an alias
    """
    with open(path, encoding='utf-8') as f:
        text = f.read()
    rules, names, folders, blocks, state = [], set(), {}, [], 'before'
    for line, words, end in directives(text, path):
        if end == '{':
            blocks.append(words)
            continue
        if end == '}':
            if blocks:
                blocks.pop()
            continue
        if words[:1] == ['server_name']:
            names.update(name.lstrip('.').lower() for name in words[1:])
        elif words[:1] == ['alias'] and len(words) == 2 and blocks and len(blocks[-1]) == 2 and blocks[-1][0] == 'location':
            folders[blocks[-1][1]] = words[1]
        if words == ['set', MARKER, '$uri'] and state == 'before':
            state = 'inside'
        elif words == ['set', MARKER, ''] and state == 'inside':
            state = 'after'
        elif state == 'inside':
            rules.append(read_rule(path, line, words, end, len(rules) + 1))
    if state != 'after':
        raise SystemExit(f'{path}: found no rewrites between set {MARKER} $uri; and set {MARKER} "";')
    return Config(rules, {name for name in names if not is_own(name, own_hosts)}, folders)


def read_rule(path, line, words, end, number):
    if end != ';' or words[:1] != ['rewrite'] or len(words) not in (3, 4):
        raise SystemExit(f'{path}:{line}: only rewrite directives can stand between the two set {MARKER}')
    pattern, replacement, flag = words[1], words[2], ''.join(words[3:])
    if not flag and replacement.startswith(('http://', 'https://', '$scheme')):
        flag = 'redirect'  # nginx redirects at once
    if flag not in FLAGS:
        raise SystemExit(f'{path}:{line}: the rule needs one of the flags {", ".join(FLAGS)}. Without it nginx goes on '
                         f'to the next directives, and the request isn\'t tagged.')
    try:
        # Python spells a named group (?P<name>...)
        regex = re.compile(re.sub(r'\(\?<(?![=!])', '(?P<', pattern))
    except re.error as e:
        raise SystemExit(f'{path}:{line}: Python cannot read the regular expression: {e}')
    return Rule(number, line, pattern, replacement, flag, regex)


def replay(uri, rules):
    """The rule that nginx applies to the URI and where it sends the request, or (None, None)."""
    for rule in rules:
        m = rule.regex.search(uri)
        if m:
            return rule, expand(rule.replacement, m)
    return None, None


def expand(replacement, match):
    """The replacement with the match's captures put in. Other variables stay as they are."""
    def value(v):
        name = v[1] or v[2] or v[3]
        if name.isdigit():
            return (match[int(name)] or '') if int(name) <= match.re.groups else ''
        groups = match.groupdict()
        return (groups[name] or '') if name in groups else v[0]
    return VARIABLE.sub(value, replacement)


def path_of(url):
    """The decoded path of a URL, without the host that nginx adds to a redirect and the arguments it carries over."""
    return unquote(urlsplit(url).path)


def is_own(host, own_hosts):
    return any(host == h or host.endswith('.' + h) for h in own_hosts)


class Replayer:
    """The config's rules applied to URIs and referers, with what it takes to judge them, each URI worked out once"""

    def __init__(self, config, own_hosts):
        self.config, self.own_hosts = config, own_hosts
        # only the folders that are on this machine can be checked
        self.folders = {prefix: folder for prefix, folder in config.folders.items() if os.path.isdir(folder)}
        self.replay = lru_cache(maxsize=None)(lambda uri: replay(uri, config.rules))
        self.target = lru_cache(maxsize=None)(self._target)
        self.referer_kind = lru_cache(maxsize=None)(self._referer_kind)

    def _target(self, uri):
        """Where a browser ends up: after the redirects of the rules, the last address, a file or a page"""
        rule, sent = self.replay(uri)
        path = path_of(sent)
        for _ in range(5):
            if rule.flag not in REDIRECTS:
                break
            rule, sent = self.replay(path)
            if rule is None:
                break
            path = path_of(sent)
        for prefix, folder in self.config.folders.items():
            if path.startswith(prefix):
                if prefix not in self.folders:
                    return Target(path, 'unknown')
                return Target(path, 'file', os.path.isfile(os.path.join(folder, path[len(prefix):])))
        return Target(path, 'page')

    def _referer_kind(self, referer):
        if not referer or referer == '-':
            return 'none'
        parts = urlsplit(referer)
        host = (parts.hostname or '').lower()
        own, alias = is_own(host, self.own_hosts), is_own(host, self.config.aliases)
        path = unquote(parts.path)
        if (own or alias) and (path.endswith('.html') or self.replay(path)[0] is not None):
            return 'legacy'
        if own:
            return 'ours'
        return 'alias' if alias else 'other'


def open_log(path):
    opener = gzip.open if path.endswith('.gz') else open
    return opener(path, 'rt', encoding='utf-8', errors='replace')


def read_logs(paths, replayer):
    """Hits of each rule, keyed by its number, hits that no rule matches and the number of unreadable lines."""
    hits = {rule.number: Hits() for rule in replayer.config.rules}
    unmatched, unreadable = Hits(), 0
    for path in paths:
        with open_log(path) as f:
            for text in f:
                try:
                    entry = json.loads(text)
                    uri = entry['uri']
                except (ValueError, KeyError, TypeError):
                    unreadable += 1
                    continue
                kind = replayer.referer_kind(entry.get('referer', ''))
                rule, sent = replayer.replay(uri)
                if rule is None:
                    unmatched.add(entry, kind, Target('', 'unknown'))
                    continue
                hits[rule.number].add(entry, kind, replayer.target(uri))
                logged = entry.get('location' if rule.flag in REDIRECTS else 'rewritten') or ''
                if path_of(logged) != path_of(sent):
                    hits[rule.number].mismatches[f'{uri} → {logged}, replay {sent}'] += 1
    return hits, unmatched, unreadable


def page_statuses(paths, pages):
    """The statuses that the main access logs show for the pages, by path"""
    statuses = defaultdict(Counter)
    for path in paths:
        with open_log(path) as f:
            for line in f:
                m = REQUEST.search(line)
                if m:
                    page = unquote(m[1].split('?', 1)[0])
                    if page in pages:
                        statuses[page][m[2]] += 1
    return statuses


@dataclass
class Outcome:
    """Where a rule's humans end up"""
    there: int = 0
    gone: int = 0  # a missing file, or a page that answers 404 or 410
    unknown: int = 0
    gone_examples: Counter = field(default_factory=Counter)


def outcome(hits, statuses):
    result = Outcome(there=hits.files.total())
    result.gone += hits.missing_files.total()
    result.gone_examples.update(hits.missing_files)
    for page, n in hits.pages.items():
        status = statuses[page].most_common(1)[0][0] if statuses.get(page) else None
        if status is None:
            result.unknown += n
        elif status in ('404', '410'):
            result.gone += n
            result.gone_examples[page] += n
        else:
            result.there += n
    result.unknown += hits.humans - result.there - result.gone - result.unknown
    return result


def show(title, counter, top):
    if counter:
        print(f'    {title}:')
        for value, n in counter.most_common(top):
            print(f'      {n:7}  {value}')


def kinds(counter):
    return ', '.join(f'{words} {counter[kind]}' for kind, words in REFERERS.items() if counter[kind])


def describe(hits, weeks, result, top):
    print(f'    {hits.count} hits from {len(hits.addresses)} addresses, {hits.first[:10]} to {hits.last[:10]}')
    print(f'    humans {hits.humans} from {len(hits.human_addresses)} addresses, by week: '
          + ' '.join(str(hits.weeks[w]) for w in weeks))
    print(f'    bots {hits.bots}, browsers with a made-up referer {hits.count - hits.bots - hits.humans}')
    print('    status ' + ', '.join(f'{status} ×{n}' for status, n in hits.statuses.most_common()))
    print(f'    referers: {kinds(hits.referer_kinds) or "-"}')
    print(f'    humans\' referers: {kinds(hits.human_referer_kinds) or "-"}')
    if result and hits.humans:
        print(f'    humans end up on what is there {result.there}, on what is gone {result.gone}'
              + (f', unknown {result.unknown}' if result.unknown else ''))
    show('URIs', hits.uris, top)
    show('our pages', hits.referers['ours'], top)
    show('other sites', hits.referers['other'], top)
    if result:
        show('gone', result.gone_examples, top)
    show(f'{hits.mismatches.total()} hits that nginx sent elsewhere than the replay', hits.mismatches, top)


def summary(rules, hits, outcomes, weeks_long):
    def numbers(test, count=None):
        found = [rule for rule in rules if test(hits[rule.number], outcomes[rule.number])]
        return ' '.join(f'#{rule.number}' + (f' ({count(hits[rule.number])})' if count else '') for rule in found) or '-'

    print('\nSummary, by the humans: browsers whose referer is none, our pages or other sites')
    print(f'  No hits: {numbers(lambda h, o: not h.count)}')
    print(f'  No humans: {numbers(lambda h, o: h.count and not h.humans)}')
    print(f'  Under a human a week: {numbers(lambda h, o: 0 < h.humans < weeks_long, lambda h: h.humans)}')
    print(f'  Other sites bring humans: {numbers(lambda h, o: h.human_referer_kinds["other"], lambda h: h.human_referer_kinds["other"])}')
    print(f'  Our pages link to them, fix those links: {numbers(lambda h, o: h.referer_kinds["ours"], lambda h: h.referer_kinds["ours"])}')
    print(f'  Most humans end up on what is gone: {numbers(lambda h, o: o.gone > o.there)}')
    print(f'  The replay differs from nginx: {numbers(lambda h, o: h.mismatches)}')


def report(rules, hits, unmatched, unreadable, statuses, top):
    found = [h for h in [*hits.values(), unmatched] if h.count]
    weeks_long = 0
    if found:
        first, last = min(h.first for h in found), max(h.last for h in found)
        try:
            days = (datetime.fromisoformat(last) - datetime.fromisoformat(first)).total_seconds() / 86400
            weeks_long = days / 7
            span = f', {days:.0f} days'
        except ValueError:
            span = ''
        print(f'Hits from {first} to {last}{span}')
    else:
        print('The logs have no hits')
    if unreadable:
        print(f'{unreadable} lines of the logs are not entries of the legacy_redirects format')
    weeks = sorted({w for h in found for w in h.weeks})
    if weeks:
        print(f'Weeks: {" ".join(weeks)} (the first and the last may be partial)')
    outcomes = {number: outcome(h, statuses) for number, h in hits.items()}
    for rule in rules:
        print(f'\n#{rule.number}  line {rule.line}  {rule.pattern} → {rule.replacement} ({rule.flag})')
        if hits[rule.number].count:
            describe(hits[rule.number], weeks, outcomes[rule.number], top)
        else:
            print('    no hits')
    if unmatched.count:
        print(f'\n{unmatched.count} hits match no rule in the config, so their rules have changed or gone since')
        describe(unmatched, weeks, None, top)
    summary(rules, hits, outcomes, weeks_long)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('config', help="the site's nginx config")
    parser.add_argument('logs', nargs='+', help='the logs in the legacy_redirects format, .gz ones too')
    parser.add_argument('--access-log', nargs='+', default=[],
                        help="the site's main access logs, .gz ones too, for the status of the pages that rules lead to")
    parser.add_argument('--own-host', action='append',
                        help='a host whose pages, and its subdomains\', are ours (default: sewing-world.ru)')
    parser.add_argument('--top', type=int, default=5, help='how many URIs and referers to show for a rule')
    args = parser.parse_args()
    own_hosts = args.own_host or ['sewing-world.ru']
    replayer = Replayer(read_config(args.config, own_hosts), own_hosts)
    hits, unmatched, unreadable = read_logs(args.logs, replayer)
    pages = {page for h in hits.values() for page in h.pages}
    statuses = page_statuses(args.access_log, pages) if args.access_log else {}
    report(replayer.config.rules, hits, unmatched, unreadable, statuses, args.top)


if __name__ == '__main__':
    main()
