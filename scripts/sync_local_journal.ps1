param(
    [Parameter(Mandatory=$true)][string]$RemoteHost,
    [string]$RemoteUser = "ops-orchestrator",
    [string]$RemoteInbox = "/srv/workspace/ops-platform/state/inbox"
)

$ErrorActionPreference = "Stop"
$LocalFile = Join-Path $PSScriptRoot "..\.local_session_journal.jsonl"
if (-not (Test-Path $LocalFile)) {
    Write-Host "No local session journal found. Skipping."
    exit 0
}

$Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$RemoteFile = "$RemoteInbox/win11_${Stamp}.jsonl"
ssh.exe "${RemoteUser}@${RemoteHost}" "mkdir -p $RemoteInbox"
scp.exe "$LocalFile" "${RemoteUser}@${RemoteHost}:${RemoteFile}"
Write-Host "Uploaded local session journal to ${RemoteHost}:${RemoteFile}"
