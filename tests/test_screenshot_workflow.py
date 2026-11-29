"""Replay the workflow's publication shell with git and gh fully simulated."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('scenario, expected_commands', [
    ('already_on_main', []),
    ('new_release', ['git commit', 'git push', 'gh pr create']),
    ('unchanged_open_pr', ['gh pr edit']),
    ('changed_open_pr', ['git commit', 'git push', 'gh pr edit']),
])
def test_publication_reruns_do_not_duplicate_commits_or_prs(tmp_path, scenario, expected_commands):
    bash = (Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Git/bin/bash.exe'
            if sys.platform == 'win32' else shutil.which('bash'))
    if not bash or not Path(bash).is_file():
        pytest.skip('Bash unavailable for workflow replay')
    lines = (ROOT / '.github/workflows/screenshots.yaml').read_text(encoding='utf-8').splitlines()
    start = next(i for i, line in enumerate(lines) if 'name: Commit image changes and open or update PR' in line)
    start = next(i for i in range(start + 1, len(lines)) if lines[i] == '        run: |')
    body = []
    for line in lines[start + 1:]:
        if line and not line.startswith('          '):
            break
        body.append(line[10:] if line else '')
    assert body, 'Publication shell must be exercised, not silently skipped'
    # No real git/gh command is called by the shell. Calls that could change a
    # branch, push commits or open/edit a PR merely print an event for assertions.
    prelude = r'''
set -euo pipefail
git() {
    case "$1" in
        add|config) return 0 ;;
        diff)
            if [ "$2" = --cached ]; then
                case "$SCENARIO" in new_release|changed_open_pr) return 1 ;; *) return 0 ;; esac
            fi
            if [ "$SCENARIO" = already_on_main ]; then return 0; else return 1; fi
            ;;
        commit|push) printf 'EVENT:git %s\n' "$1" ;;
        *) printf 'Unexpected simulated git command: %s\n' "$*" >&2; return 99 ;;
    esac
}
gh() {
    if [ "$1 $2" = 'pr list' ]; then
        case "$SCENARIO" in unchanged_open_pr|changed_open_pr) printf '37\n' ;; esac
    elif [ "$1 $2" = 'pr create' ] || [ "$1 $2" = 'pr edit' ]; then
        printf 'EVENT:gh pr %s\n' "$2"
    else
        printf 'Unexpected simulated gh command: %s\n' "$*" >&2; return 99
    fi
}
python() { printf 'images_readme/ss_jump.png\nimages_readme/ss_trade.png\n'; }
'''
    script = tmp_path / 'publication.bash'
    script.write_text(prelude + '\n'.join(body) + '\n', encoding='utf-8', newline='\n')
    env = dict(os.environ, SCENARIO=scenario, DEFAULT_BRANCH='main',
               RELEASE_TAG=(ROOT / 'VERSION').read_text(encoding='utf-8').strip(),
               SCREENSHOT_BRANCH='automation/screenshots-release-42',
               GITHUB_REPOSITORY='example/edcm', PR_BODY_FILE='description.md')
    result = subprocess.run([str(bash), str(script)], env=env, text=True,
                            capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert [line.removeprefix('EVENT:') for line in result.stdout.splitlines()
            if line.startswith('EVENT:')] == expected_commands
