/**
 * Installs and updates calu on the machine the extension runs on (the remote host, WSL or dev
 * container). The commands are built in `shared/bootstrap.ts`; they may need sudo, so they run in a
 * terminal where the person types the password. Nothing starts without the answer to a modal.
 *
 *     Installer.install()  -> modal with the command -> terminal: curl install.sh | sudo bash
 *     Installer.update()   -> modal with the command -> terminal: sudo calu upgrade
 *                             (without sudo for an installation of the user's own)
 *                          -> both: the terminal waits for Enter at the end and closes;
 *                             then the extension connects
 *     Installer.checkClaude()
 *       -> looks for `claude`, runs `claude --version`; reports, never installs
 */

import { execFile } from 'node:child_process';
import * as vscode from 'vscode';
import { hostFacts, realCaluPath } from './bridge';
import { findExecutable } from './caluCommand';
import { CLAUDE_DOCS_URL, claudeCheck, installCommand, installSource, terminalScript, updateCommand, type ClaudeCheck } from './shared/bootstrap';

/** Installs calu in a terminal after asking the user (see the module comment). */
export class Installer {
  /**
   * @param output Receives the commands that were started and errors.
   */
  constructor(private readonly output: vscode.OutputChannel) {}

  /**
   * Ask the user (modal) and install calu as root in a terminal.
   *
   * @returns True once the terminal was closed, however the installation ended; false if the user
   *   declined or the setting `calu.install.source` is wrong (an error message says so).
   */
  async install(): Promise<boolean> {
    let command: string;
    try {
      command = installCommand(this.source());
    } catch (error) {
      return this.failed(error instanceof Error ? error.message : String(error));
    }
    const where = vscode.env.remoteName ? `on this ${vscode.env.remoteName} machine` : 'on this machine';
    return this.inTerminal(
      `Install calu ${where}?`,
      'It is installed as root, so that a coding agent, which runs as you, cannot change it. The terminal ' +
        `asks for your sudo password and then for the database. This runs:\n\n${command}`,
      'Install in Terminal',
      command,
    );
  }

  /**
   * Ask the user (modal) and update calu in a terminal.
   *
   * @returns As `install`.
   */
  async update(): Promise<boolean> {
    const command = updateCommand(realCaluPath());
    return this.inTerminal('Update calu?', `This runs in a terminal:\n\n${command}`, 'Update in Terminal', command);
  }

  /**
   * Show a command in a modal, run it in a new terminal, and wait until that terminal is closed.
   *
   * @param question The modal's question.
   * @param detail The text below it.
   * @param action The button that starts it.
   * @param command The shell line.
   * @returns True once the terminal was closed; false if the user declined.
   */
  private async inTerminal(question: string, detail: string, action: string, command: string): Promise<boolean> {
    const answer = await vscode.window.showInformationMessage(question, { modal: true, detail }, action, 'Copy Command');
    if (answer === 'Copy Command') await vscode.env.clipboard.writeText(command);
    if (answer !== action) return false;
    this.output.appendLine(`[calu] in a terminal: ${command}`);
    const terminal = vscode.window.createTerminal({ name: 'calu installation', shellPath: '/bin/bash', shellArgs: ['-c', terminalScript(command)] });
    const closed = new Promise<void>((resolve) => {
      const listener = vscode.window.onDidCloseTerminal((other) => {
        if (other !== terminal) return;
        listener.dispose();
        resolve();
      });
    });
    terminal.show();
    await closed;
    return true;
  }

  /**
   * Look for Claude Code and ask it for its version. Nothing is installed.
   *
   * @returns What was found (see `claudeCheck`); never throws.
   */
  async checkClaude(): Promise<ClaudeCheck> {
    const found = findExecutable('claude', hostFacts());
    if (!found) return claudeCheck(undefined, '');
    const version = await new Promise<string>((resolve) => {
      execFile(found.path, ['--version'], { timeout: 15000 }, (error, stdout) => resolve(error ? '' : String(stdout)));
    });
    return claudeCheck(found.path, version);
  }

  /**
   * Tell the user that Claude Code is missing and where its install instructions are.
   *
   * @param check The result of `checkClaude` with `found: false`.
   * @returns A promise that resolves after the user's choice was handled.
   */
  async reportClaudeMissing(check: Extract<ClaudeCheck, { found: false }>): Promise<void> {
    const choice = await vscode.window.showWarningMessage(`calu: ${check.message}`, 'Open Instructions');
    if (choice === 'Open Instructions') await vscode.env.openExternal(vscode.Uri.parse(CLAUDE_DOCS_URL, true));
  }

  /**
   * Show the command that installs calu as root, with a button that copies it.
   *
   * @returns A promise that resolves after the user's choice was handled.
   * @throws (rejects) Error if `calu.install.source` is wrong (see `source`); nothing is shown then.
   */
  async showRootInstall(): Promise<void> {
    const command = installCommand(this.source());
    const choice = await vscode.window.showInformationMessage(
      'This command installs calu as root. Run it in a terminal (it asks for your sudo password):',
      { modal: true, detail: command },
      'Copy Command',
    );
    if (choice === 'Copy Command') await vscode.env.clipboard.writeText(command);
  }

  /**
   * Read the install source from the `calu.install.source` setting.
   *
   * @returns The source (see `installSource`).
   * @throws Error if the setting names no git repository.
   */
  source(): string {
    return installSource(vscode.workspace.getConfiguration('calu').get('install.source'));
  }

  /**
   * Show an error with a button that opens the log.
   *
   * @param message What failed.
   * @returns False (for `return this.failed(...)`).
   */
  private failed(message: string): boolean {
    this.output.appendLine(`[calu] ${message}`);
    void vscode.window.showErrorMessage(`calu: ${message}`, 'Show Log').then((choice) => {
      if (choice === 'Show Log') this.output.show(true);
    });
    return false;
  }
}
