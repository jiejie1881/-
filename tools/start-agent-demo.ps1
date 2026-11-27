param(
    [switch]$Reset,
    [ValidatePattern('^[0-9a-f]{12}$')][string]$RunId,
    [ValidateRange(1024, 65535)][int]$BackendPort = 8000,
    [ValidateRange(1024, 65535)][int]$FrontendPort = 8080,
    [string]$ModelEnvFile = '.env',
    [string]$DependencyImage,
    [ValidateRange(1, 500)][int]$ModelMaxCalls = 24,
    [ValidateRange(1, 1000000)][int]$ModelReserveMicroCny = 100000
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$composeFile = Join-Path $repo 'docker-compose.yml'
Set-Location -LiteralPath $repo
if ($BackendPort -eq $FrontendPort) { throw '前后端须使用不同端口' }
if ($RunId -and $Reset) { throw '指定独立运行编号时不能使用 Reset' }
docker info --format '{{.ServerVersion}}'
if ($LASTEXITCODE -ne 0) { throw 'Docker 引擎不可用，Demo 未启动' }

$stateDirectory = Join-Path $repo 'local-credentials/agent-demo'
$activeFile = Join-Path $stateDirectory 'active'
$run = if ($RunId) {
    $RunId
} elseif ((Test-Path -LiteralPath $activeFile) -and !$Reset) {
    (Get-Content -LiteralPath $activeFile -Raw).Trim()
} else {
    [guid]::NewGuid().ToString('N').Substring(0, 12)
}
if ($run -notmatch '^[0-9a-f]{12}$') { throw '无效演示环境标识' }
$schema = "logistics_agent_demo_$run"
$project = "logistics-agent-demo-$run"
$config = Join-Path $stateDirectory "$run.env"

if ($Reset -and (Test-Path -LiteralPath $activeFile)) {
    $previous = (Get-Content -LiteralPath $activeFile -Raw).Trim()
    if ($previous -notmatch '^[0-9a-f]{12}$') { throw '无效旧演示环境标识' }
    $previousConfig = Join-Path $stateDirectory "$previous.env"
    docker compose -f $composeFile --env-file $previousConfig -p "logistics-agent-demo-$previous" stop
    if ($LASTEXITCODE -ne 0) { throw '旧演示环境停止失败' }
}

if (!(Test-Path -LiteralPath $config)) {
    New-Item -ItemType Directory -Path $stateDirectory -Force | Out-Null
    $dbPassword = [guid]::NewGuid().ToString('N')
    $rootPassword = [guid]::NewGuid().ToString('N')
    $demoPassword = [guid]::NewGuid().ToString('N')
    $jwtSecret = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
    $receipt = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
    $configLines = @(
        "MYSQL_DATABASE=$schema"
        'MYSQL_USER=demoapp'
        "MYSQL_PASSWORD=$dbPassword"
        "MYSQL_ROOT_PASSWORD=$rootPassword"
        "DATABASE_URL=mysql+pymysql://demoapp:$dbPassword@mysql:3306/$schema"
        "JWT_SECRET_KEY=$jwtSecret"
        "AGENT_DRAFT_RECEIPT_SECRET=$receipt"
        "AGENT_DEMO_PASSWORD=$demoPassword"
        'BIND_ADDRESS=127.0.0.1'
        "BACKEND_PORT=$BackendPort"
        "FRONTEND_PORT=$FrontendPort"
        'APP_ENVIRONMENT=development'
        'RUN_MIGRATIONS=true'
        'AGENT_WRITE_TOOLS_ENABLED=true'
        'MODEL_BUDGET_ENABLED=true'
        'MODEL_BUDGET_PATH=/app/agent_data/model-budget-v1.sqlite3'
        "MODEL_BUDGET_MAX_CALLS=$ModelMaxCalls"
        "MODEL_BUDGET_RESERVE_MICRO_CNY=$ModelReserveMicroCny"
        "MODEL_BUDGET_MAX_MICRO_CNY=$($ModelMaxCalls * $ModelReserveMicroCny)"
        'AGENT_DRAFT_ACCEPT_ENABLED=true'
        'AGENT_DRAFT_ACCEPT_ADMIN_ENABLED=true'
        'AGENT_PLAN_PUBLISH_ENABLED=true'
        'AGENT_PLAN_PUBLISH_ADMIN_ENABLED=true'
        'DISPATCH_ORIGIN_NAME=长沙仓库'
        'DISPATCH_ORIGIN_LATITUDE=28.2044615'
        'DISPATCH_ORIGIN_LONGITUDE=112.8911692'
        'DISPATCH_MAP_DEMO_COORDINATES=true'
    )
    Set-Content -LiteralPath $config -Value $configLines -Encoding utf8
}

# Read the provider credential from its existing source, without a second file copy.
$previousProviderValues = @{}
if (Test-Path -LiteralPath $ModelEnvFile -PathType Leaf) {
    foreach ($line in Get-Content -LiteralPath $ModelEnvFile -Encoding utf8) {
        if ($line -match '^(AGENT_PROVIDER|AGENT_MODEL|AGENT_API_KEY|AGENT_BASE_URL|AGENT_TIMEOUT|DISPATCH_MAP_TENCENT_KEY)=(.*)$') {
            $name = $Matches[1]
            if (!$previousProviderValues.ContainsKey($name)) {
                $previousProviderValues[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
            }
            [Environment]::SetEnvironmentVariable($name, $Matches[2].Trim().Trim('"', "'"), 'Process')
        }
    }
} elseif ($PSBoundParameters.ContainsKey('ModelEnvFile')) {
    throw '指定的模型配置文件不存在'
}

try {
    # Compose gives shell environment variables precedence over its env file.
    # Check the resolved isolation settings without printing any credentials.
    $effectiveJson = docker compose -f $composeFile --env-file $config -p $project config --format json
    if ($LASTEXITCODE -ne 0) { throw '无法解析演示 Compose 配置' }
    $effective = $effectiveJson | ConvertFrom-Json
    $backend = $effective.services.backend.environment
    $mysql = $effective.services.mysql.environment
    $binds = @($effective.services.backend.ports[0].host_ip, $effective.services.frontend.ports[0].host_ip)
    if (
        $effective.name -cne $project -or $mysql.MYSQL_DATABASE -cne $schema -or
        $backend.DATABASE_URL -cnotmatch "^mysql\+pymysql://demoapp:[0-9a-f]{32}@mysql:3306/$schema$" -or
        $backend.MODEL_BUDGET_PATH -cne '/app/agent_data/model-budget-v1.sqlite3' -or
        $backend.APP_ENVIRONMENT -cne 'development' -or $backend.DISPATCH_MAP_DEMO_COORDINATES -cne 'true' -or
        @($binds | Where-Object { $_ -ne '127.0.0.1' }).Count -ne 0
    ) {
        throw '演示环境隔离校验失败，请核对当前 Shell 中的 Compose 覆盖变量'
    }
    if (!$RunId) { Set-Content -LiteralPath $activeFile -Value $run -Encoding utf8 }
    if ($DependencyImage) {
        docker image inspect $DependencyImage --format '{{.Id}}'
        if ($LASTEXITCODE -ne 0) { throw '本机未找到给定的依赖镜像' }
        docker build -f backend/Dockerfile.demo-local --build-arg "DEPENDENCY_IMAGE=$DependencyImage" -t "${project}-backend" backend
        if ($LASTEXITCODE -ne 0) { throw '当前后端源码打包失败' }
        docker compose -f $composeFile --env-file $config -p $project build frontend
        if ($LASTEXITCODE -ne 0) { throw '当前前端源码打包失败' }
        docker compose -f $composeFile --env-file $config -p $project up --no-build --wait --wait-timeout 180
    } else {
        docker compose -f $composeFile --env-file $config -p $project up --build --wait --wait-timeout 180
    }
    if ($LASTEXITCODE -ne 0) { throw '演示服务启动失败' }

    $credentialLine = Get-Content -LiteralPath $config -Encoding utf8 | Where-Object { $_ -match '^AGENT_DEMO_PASSWORD=[0-9a-f]{32}$' }
    if (!$credentialLine) { throw '演示密码缺失' }
    $env:AGENT_DEMO_DATABASE = $schema
    $env:AGENT_DEMO_PASSWORD = $credentialLine.Split('=', 2)[1]
    try {
        docker compose -f $composeFile --env-file $config -p $project exec -T -e AGENT_DEMO_DATABASE -e AGENT_DEMO_PASSWORD backend python -m app.demo_seed --initialize-budget
        if ($LASTEXITCODE -ne 0) { throw '演示数据初始化失败' }
    } finally {
        Remove-Item Env:AGENT_DEMO_DATABASE, Env:AGENT_DEMO_PASSWORD -ErrorAction SilentlyContinue
    }
    Write-Output ("后台 http://127.0.0.1:" + $effective.services.frontend.ports[0].published)
    Write-Output ("司机 API http://127.0.0.1:" + $effective.services.backend.ports[0].published + "/api/driver")
    Write-Output "演示登录密码保存在 $config 的 AGENT_DEMO_PASSWORD"
} finally {
    foreach ($name in $previousProviderValues.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previousProviderValues[$name], 'Process')
    }
}
