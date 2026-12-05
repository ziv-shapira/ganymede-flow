# ganymede-flow for VS Code

Syntax highlighting plus diagnostics, hover, go to definition, outline and completion from `gmd lsp`.

    cd editors/vscode
    npm install
    npx @vscode/vsce package --no-dependencies     # bundles into dist/, then makes ganymede-flow-0.8.0.vsix
    code --install-extension ganymede-flow-0.8.0.vsix

The extension ships as a single bundled file (`dist/extension.js`, built with esbuild by `npm run bundle`), so the
package holds a handful of files instead of all of `node_modules`. After editing `extension.js`, run
`npm run bundle` again before trying it in VS Code.

If `gmd` is not on your PATH (you did not `pip install -e .`), set this in VS Code settings:

    "ganymede.server.command": ["python", "-m", "ganymede_flow_cli", "lsp"]

Other editors: point any LSP client at the command `gmd lsp` for files ending in `.gmd`.
