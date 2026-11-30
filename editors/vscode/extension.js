// Starts `gmd lsp` (or the command in the `flow.server.command` setting) for .flow files.
const vscode = require('vscode');
const { LanguageClient } = require('vscode-languageclient/node');

let client;

function activate(context) {
  const [command, ...args] = vscode.workspace.getConfiguration('flow').get('server.command') || ['gmd', 'lsp'];
  client = new LanguageClient(
    'flow',
    'Flow',
    { run: { command, args }, debug: { command, args } },
    { documentSelector: [{ scheme: 'file', language: 'flow' }] }
  );
  context.subscriptions.push({ dispose: () => client && client.stop() });
  return client.start();
}

function deactivate() {
  return client ? client.stop() : undefined;
}

module.exports = { activate, deactivate };
