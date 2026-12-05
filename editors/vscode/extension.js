// Starts `gmd lsp` (or the command in the `ganymede.server.command` setting) for .gmd files.
const vscode = require('vscode');
const { LanguageClient } = require('vscode-languageclient/node');

let client;

function activate(context) {
  const [command, ...args] = vscode.workspace.getConfiguration('ganymede').get('server.command') || ['gmd', 'lsp'];
  client = new LanguageClient(
    'ganymede',
    'ganymede-flow',
    { run: { command, args }, debug: { command, args } },
    { documentSelector: [{ scheme: 'file', language: 'ganymede' }] }
  );
  context.subscriptions.push({ dispose: () => client && client.stop() });
  return client.start();
}

function deactivate() {
  return client ? client.stop() : undefined;
}

module.exports = { activate, deactivate };
