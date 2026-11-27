$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$stateDirectory = Join-Path $repo 'local-credentials/agent-demo'
$run = (Get-Content -LiteralPath (Join-Path $stateDirectory 'active') -Raw).Trim()
if ($run -notmatch '^[0-9a-f]{12}$') { throw '演示环境标识无效' }
$config = Join-Path $stateDirectory "$run.env"
$credentialLine = Get-Content -LiteralPath $config -Encoding utf8 |
    Where-Object { $_ -match '^AGENT_DEMO_PASSWORD=[0-9a-f]{32}$' }
if (!$credentialLine) { throw '演示密码缺失' }
$previousDatabase = $env:AGENT_DEMO_DATABASE
$previousPassword = $env:AGENT_DEMO_PASSWORD
$env:AGENT_DEMO_DATABASE = "logistics_agent_demo_$run"
$env:AGENT_DEMO_PASSWORD = $credentialLine.Split('=', 2)[1]
try {
    Get-Content -LiteralPath (Join-Path $PSScriptRoot 'verify-agent-demo.py') -Raw -Encoding utf8 |
        docker compose -f (Join-Path $repo 'docker-compose.yml') --env-file $config -p "logistics-agent-demo-$run" `
            exec -T -e AGENT_DEMO_DATABASE -e AGENT_DEMO_PASSWORD backend python - --mysql
    if ($LASTEXITCODE -ne 0) { throw 'MySQL 与 Agent 端到端验收未通过' }
} finally {
    $env:AGENT_DEMO_DATABASE = $previousDatabase
    $env:AGENT_DEMO_PASSWORD = $previousPassword
}
