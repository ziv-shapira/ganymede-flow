# Ganymede for VS Code

Syntax highlighting plus diagnostics, hover, go to definition, outline and completion from `gmd lsp`.

    cd editors/vscode
    npm install
    npx @vscode/vsce package          # makes ganymede_flow-0.7.0.vsix
    code --install-extension ganymede_flow-0.7.0.vsix

If `gmd` is not on your PATH (you did not `pip install -e .`), set this in VS Code settings:

    "ganymede.server.command": ["python", "-m", "ganymede_flow_cli", "lsp"]

Other editors: point any LSP client at the command `gmd lsp` for files ending in `.gmd`.
