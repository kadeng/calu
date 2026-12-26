/**
 * Pure logic of installing calu (no `vscode` import): the commands that install and update calu,
 * and how `claude` is reported. The dialogs and the terminal are in `src/bootstrap.ts`.
 *
 *     install  ──► curl <install.sh of the source> | sudo bash        (typed into a terminal)
 *     update   ──► sudo calu upgrade, or `calu upgrade` for an installation of the user's own
 *     claude   ──► only checked (`claude --version`) and reported with CLAUDE_DOCS_URL;
 *                  never installed by the extension
 *
 * calu is installed as root, so that a coding agent, which runs as the user, cannot change it.
 */

import { shellQuote } from './serverCommand';

/** Default of the `calu.install.source` setting. */
export const DEFAULT_INSTALL_SOURCE = 'git+https://github.com/kadeng/calu';

/** Where the user reads how to install Claude Code. */
export const CLAUDE_DOCS_URL = 'https://docs.anthropic.com/en/docs/claude-code';

/** Where `install.sh` puts an installation made as root, with a slash at the end. */
export const ROOT_INSTALLATION = '/usr/local/lib/calu/';

/**
 * Check the `calu.install.source` setting.
 *
 * @param source The setting's value (any type).
 * @returns The trimmed source, or `DEFAULT_INSTALL_SOURCE` for a non-string or empty value.
 * @throws Error if the source is no `https://` address of a git repository (with or without
 *   `git+` in front, and `@ref` at the end).
 */
export function installSource(source: unknown): string {
  const text = typeof source === 'string' ? source.trim() : '';
  if (!text) return DEFAULT_INSTALL_SOURCE;
  if (!/^(git\+)?https:\/\/[^\s@]+(@[A-Za-z0-9._/-]+)?$/.test(text)) {
    throw new Error(`calu.install.source must be the https:// address of a git repository, not ${text}`);
  }
  return text;
}

/**
 * Return the command that installs calu as root, with bubblewrap and socat for the sandbox.
 *
 * It downloads `install.sh` with curl and runs it through sudo, which asks for the password. The
 * script comes from the repository itself if that is on GitHub, else from calu's own.
 *
 * @param source What to install (`installSource`).
 * @returns A shell line.
 */
export function installCommand(source: string): string {
  const [, url, ref] = /^(?:git\+)?(https:\/\/[^\s@]+?)(?:\.git)?(?:@(.+))?$/.exec(source) ?? [];
  const github = /^https:\/\/github\.com\/([^/]+\/[^/]+)$/.exec(url ?? '')?.[1];
  const script = `https://raw.githubusercontent.com/${github ? `${github}/${ref ?? 'main'}` : 'kadeng/calu/main'}/install.sh`;
  const options = ['--with-sandbox'];
  if (url && (source !== DEFAULT_INSTALL_SOURCE)) options.push('--source', url, ...(ref ? ['--ref', ref] : []));
  return `curl -fsSL ${shellQuote(script)} | sudo bash -s -- ${options.map(shellQuote).join(' ')}`;
}

/**
 * Tell whether a `calu` program belongs to an installation made as root.
 *
 * @param realPath The path of the program with its links resolved.
 * @returns True below `ROOT_INSTALLATION`.
 */
export function isRootInstallation(realPath: string | undefined): boolean {
  return realPath !== undefined && realPath.startsWith(ROOT_INSTALLATION);
}

/**
 * Return the command that updates calu.
 *
 * @param realPath The path of the `calu` that runs, with its links resolved.
 * @returns `sudo calu upgrade` for an installation made as root, else `calu upgrade`.
 */
export function updateCommand(realPath: string | undefined): string {
  return isRootInstallation(realPath) ? 'sudo calu upgrade' : 'calu upgrade';
}

/**
 * Wrap a command for a terminal that shows it first and stays open until the user has read its end.
 *
 * @param command The shell line.
 * @returns A script for `bash -c`. It ends with the command's exit code.
 */
export function terminalScript(command: string): string {
  return [
    `printf '%s\\n\\n' ${shellQuote(`$ ${command}`)}`,
    command,
    'code=$?',
    `read -r -p $'\\nPress Enter to close this terminal. VSCode connects to calu then. '`,
    'exit $code',
  ].join('\n');
}

/** What is known about `claude` on the machine. */
export type ClaudeCheck =
  | { found: true; path: string; version: string }
  | { found: false; message: string };

/**
 * Build the report about `claude` from the lookup and the output of `claude --version`.
 *
 * @param path Path of `claude`, or undefined if it was not found.
 * @param versionOutput Standard output of `claude --version`; "" if it could not be run.
 * @returns `{found: true, path, version}` (version: the first line of the output, "unknown
 *   version" if empty), or `{found: false, message}` with the address of the install
 *   instructions. The extension never installs Claude Code.
 */
export function claudeCheck(path: string | undefined, versionOutput: string): ClaudeCheck {
  if (!path) {
    return {
      found: false,
      message:
        `Claude Code (\`claude\`) was not found on this machine. Install it as described at ${CLAUDE_DOCS_URL} ` +
        'and run `claude` once in a terminal in the project folder to sign in.',
    };
  }
  const version = versionOutput.split('\n')[0].trim() || 'unknown version';
  return { found: true, path, version };
}
