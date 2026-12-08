$ErrorActionPreference = "Stop"

$repoRoot = (& git rev-parse --show-toplevel 2>$null)
if ($LASTEXITCODE -ne 0 -or -not $repoRoot) {
    Write-Error "Run this check from inside the repository."
    exit 2
}
$repoRoot = $repoRoot.Trim()

$branch = (& git -C $repoRoot branch --show-current 2>$null).Trim()
if ($branch -ne "native-rewrite") {
    Write-Error "Push check only permits the native-rewrite branch; current branch is '$branch'."
    exit 2
}

$tracked = @(& git -C $repoRoot ls-files --cached)
$issues = [System.Collections.Generic.List[string]]::new()
$generatedPathPattern = '(?i)(^|/)(bin|obj|\.vs|publish|target|node_modules|dist|build|logs|cache|__pycache__|\.pytest_cache)(/|$)|\.(pyc|pyo|user)$'
$privateDataPathPattern = '(?i)(^|/)(clipboard[^/]*|notes[^/]*|sticky_notes[^/]*|file_tray)\.json$'
$textExtensions = @(
    '.bat', '.cmd', '.config', '.cs', '.csproj', '.css', '.html', '.json', '.md',
    '.props', '.ps1', '.py', '.rs', '.sln', '.targets', '.toml', '.ts', '.tsx',
    '.txt', '.xml', '.yaml', '.yml'
)
$slash = [string][char]92
$windowsUserPathPattern = '(?i)[A-Z]:' + $slash + $slash + 'Users' + $slash + $slash + '[^\s"'']+'
$sensitivePatterns = @(
    @{ Name = 'email address'; Pattern = '(?i)[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}' },
    @{ Name = 'absolute user path'; Pattern = $windowsUserPathPattern },
    @{ Name = 'credential or token'; Pattern = '(?i)(gh[pousr]_[A-Za-z0-9_]{30,}|github_pat_[A-Za-z0-9_]{30,}|xox[baprs]-[A-Za-z0-9-]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----|(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password)\s*[:=]\s*["'']?[A-Za-z0-9/+=_-]{12,})' }
)

foreach ($path in $tracked) {
    if ($path -match $generatedPathPattern) {
        $issues.Add("generated/build output: $path")
        continue
    }
    if ($path -match $privateDataPathPattern) {
        $issues.Add("private app data: $path")
        continue
    }

    $extension = [System.IO.Path]::GetExtension($path).ToLowerInvariant()
    if ($extension -notin $textExtensions) {
        continue
    }

    $content = (& git -C $repoRoot show ":$path" 2>$null) -join "`n"
    if ($LASTEXITCODE -ne 0) {
        $issues.Add("could not inspect tracked content: $path")
        continue
    }
    foreach ($pattern in $sensitivePatterns) {
        if ($content -match $pattern.Pattern) {
            $issues.Add("$($pattern.Name): $path")
        }
    }
}

if ($issues.Count -gt 0) {
    Write-Error ("Pre-push check failed:`n - " + ($issues -join "`n - "))
    exit 1
}

Write-Output "Pre-push check passed: $($tracked.Count) tracked files inspected on $branch."
