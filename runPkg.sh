#!/bin/bash

# Define output package name
OUTPUT_NAME="speech_service_pkg_$(date +%Y%m%d_%H%M%S).tar.gz"

# Remove existing package if it exists
if [ -f "$OUTPUT_NAME" ]; then
    echo "Removing existing package..."
    rm "$OUTPUT_NAME"
fi

echo "Start packaging..."

# Create the package
# Exclude:
# - .git, .gitignore, .idea, .vscode (VCS and IDE files)
# - __pycache__, *.pyc (Python artifacts)
# - server/tests (Test files)
# - Dockerfile, server.spec (Build/Packaging configs)
# - dep.sh, pack.sh, pack.bat (Dev/Deploy scripts)
# - package-lock.json (Node artifacts if any)
# - runPkg.sh (Self)
# - .DS_Store (Mac system files)

tar -czvf "$OUTPUT_NAME" \
    --exclude='.git' \
    --exclude='.gitignore' \
    --exclude='.idea' \
    --exclude='.trae' \
    --exclude='.vscode' \
    --exclude='*/__pycache__' \
    --exclude='*.pyc' \
    --exclude='*/server/tests' \
    --exclude='server.spec' \
    --exclude='dep.sh' \
    --exclude='pack.bat' \
    --exclude='pack.sh' \
    --exclude='runPkg.sh' \
    --exclude='package-lock.json' \
    --exclude='node_modules' \
    --exclude='doc' \
    --exclude='venv' \
    --exclude='.venv' \
    --exclude='.DS_Store' \
    --exclude='._*' \
    --exclude='degug' \
    --exclude='*.tar.gz' \
    --exclude='dist' \
    --exclude='build' \
    .

echo "Packaging complete: $OUTPUT_NAME"
