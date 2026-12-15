# HealOps agent installation

Use Windows with Python 3.11 or later. Install the standalone agent from the HealOps-AI workspace root.

```powershell
python -m venv .agent-venv
.\.agent-venv\Scripts\python.exe -m pip install .\healops_agent
.\.agent-venv\Scripts\healops-agent.exe --version
```

The package installs in its own environment and requires no HealOps backend or demo package on the monitored host. Use the account that can read the specific processes and log files you authorize. On Windows, credentials are protected with current-user DPAPI and stored under an owner-and-SYSTEM ACL. Use the same Windows account to enroll and run the agent. [Microsoft DPAPI documentation](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)

## Run the two lab applications

In two separate PowerShell windows, start the applications from their existing independent workspace. The examples assume the Phase B environments are installed and use the default ports.

```powershell
Set-Location "$env:USERPROFILE\OneDrive\Desktop\HealOps-Demo-Lab\hospital-app"
.\.venv\Scripts\python.exe -m hospital_app
```

```powershell
Set-Location "$env:USERPROFILE\OneDrive\Desktop\HealOps-Demo-Lab\inventory-app"
.\.venv\Scripts\python.exe -m inventory_app
```

Start the HealOps backend in a third window from the main workspace using its existing Atlas configuration.

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000 --ws-max-size 4096 --no-access-log
```

## Enroll and register the applications

Run the following in another PowerShell window from HealOps-AI. Use an existing dashboard administrator. The enrollment token goes to the agent over standard input, and the agent encrypts the bearer credential locally.

```powershell
$healopsBackend = 'http://127.0.0.1:8000'
$healopsCli = (Resolve-Path .\.agent-venv\Scripts\healops-agent.exe).Path
$healopsLab = (Resolve-Path ..\HealOps-Demo-Lab).Path
$healopsWork = Join-Path $PWD '.agent-state'
New-Item -ItemType Directory -Force -Path $healopsWork | Out-Null
$healopsConfig = Join-Path $healopsWork 'demo-agent.toml'
$healopsState = Join-Path $healopsWork 'windows-demo'
$healopsLoginName = Read-Host 'HealOps administrator username'
$healopsLoginSecret = Read-Host 'HealOps administrator password' -AsSecureString
$healopsLoginBody = @{
    username = $healopsLoginName
    password = ([pscredential]::new($healopsLoginName, $healopsLoginSecret)).GetNetworkCredential().Password
} | ConvertTo-Json -Compress
$healopsAccess = Invoke-RestMethod -Method Post -Uri "$healopsBackend/api/v1/auth/token" -ContentType 'application/json' -Body $healopsLoginBody
Remove-Variable healopsLoginSecret, healopsLoginBody
$healopsHeaders = @{ Authorization = "Bearer $($healopsAccess.data.access_token)" }

$healopsHospitalProc = Get-Process -Id ([int](Read-Host 'Hospital server PID from its Uvicorn startup log'))
$healopsInventoryProc = Get-Process -Id ([int](Read-Host 'Inventory server PID from its Uvicorn startup log'))
$healopsAgent = (Invoke-RestMethod -Method Post -Uri "$healopsBackend/api/v1/agents/enrollment-tokens" -Headers $healopsHeaders -ContentType 'application/json' -Body '{"name":"Windows Demo Agent"}').data
$healopsUtf8 = [System.Text.UTF8Encoding]::new($false)
$healopsToml = @"
backend_url = "$healopsBackend"
allow_http_loopback = true
"@
[IO.File]::WriteAllText($healopsConfig, $healopsToml, $healopsUtf8)
$healopsAgent.enrollment_token | & $healopsCli --config $healopsConfig --state-dir $healopsState enroll
if ($LASTEXITCODE -ne 0) { throw 'Enrollment failed' }

function Register-HealOpsDemo($Name, $Url) {
    $body = @{
        name = $Name
        base_url = $Url
        health_check_path = '/health/live'
        monitoring_mode = 'MANAGED'
        technology = 'FastAPI'
        agent_id = $healopsAgent.agent_id
        monitoring_interval_seconds = 10
        sandbox = $true
    } | ConvertTo-Json -Compress
    (Invoke-RestMethod -Method Post -Uri "$healopsBackend/api/v1/applications" -Headers $healopsHeaders -ContentType 'application/json' -Body $body).data
}
$healopsHospital = Register-HealOpsDemo 'Hospital Demo' 'http://127.0.0.1:8101'
$healopsInventory = Register-HealOpsDemo 'Inventory Demo' 'http://127.0.0.1:8102'
$healopsHospitalExe = ConvertTo-Json -InputObject $healopsHospitalProc.Path -Compress
$healopsInventoryExe = ConvertTo-Json -InputObject $healopsInventoryProc.Path -Compress
$healopsHospitalLog = ConvertTo-Json -InputObject (Join-Path $healopsLab 'hospital-app\runtime\requests.jsonl') -Compress
$healopsInventoryLog = ConvertTo-Json -InputObject (Join-Path $healopsLab 'inventory-app\runtime\requests.jsonl') -Compress

$healopsToml = @"
backend_url = "$healopsBackend"
allow_http_loopback = true

[[applications]]
application_id = "$($healopsHospital.application_id)"
service = "hospital"
health_url = "http://127.0.0.1:8101/health/live"
[applications.process]
pid = $($healopsHospitalProc.Id)
executable = $healopsHospitalExe
required_arguments = ["-m", "hospital_app"]
[[applications.probes]]
name = "ready"
category = "readiness"
url = "http://127.0.0.1:8101/health/ready"
[applications.metrics]
url = "http://127.0.0.1:8101/metrics"
keys = ["requests_total", "rss_bytes"]
[[applications.logs]]
name = "requests"
service = "hospital"
path = $healopsHospitalLog
start_at_beginning = true
approved_messages = ["appointment booking completed"]

[[applications]]
application_id = "$($healopsInventory.application_id)"
service = "inventory"
health_url = "http://127.0.0.1:8102/health/live"
[applications.process]
pid = $($healopsInventoryProc.Id)
executable = $healopsInventoryExe
required_arguments = ["-m", "inventory_app"]
[[applications.probes]]
name = "ready"
category = "readiness"
url = "http://127.0.0.1:8102/health/ready"
[applications.metrics]
url = "http://127.0.0.1:8102/metrics"
keys = ["requests_total", "rss_bytes"]
[[applications.logs]]
name = "requests"
service = "inventory"
path = $healopsInventoryLog
start_at_beginning = true
approved_messages = ["stock order completed"]
"@
[IO.File]::WriteAllText($healopsConfig, $healopsToml, $healopsUtf8)
Remove-Variable healopsAgent, healopsAccess, healopsHeaders
& $healopsCli --config $healopsConfig --state-dir $healopsState validate
& $healopsCli --config $healopsConfig --state-dir $healopsState diagnostics
& $healopsCli --config $healopsConfig --state-dir $healopsState start
```

The Phase B demo apps emit request logs when they process normal demo transactions. If the log files are empty, a separate demo client can submit the following synthetic operations. The monitoring agent itself sends only read-only probes to the demos.

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8101/api/appointments -ContentType 'application/json' -Body '{"clinic":"general","slot":9}' | Out-Null
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8102/api/orders -ContentType 'application/json' -Body '{"sku":"gloves","quantity":1}' | Out-Null
```

Press Ctrl+C to stop only the agent. Buffered observations and log offsets persist in its state directory. Run the status command from another shell to view the local queue.

```powershell
.\.agent-venv\Scripts\healops-agent.exe --config .\.agent-state\demo-agent.toml --state-dir .\.agent-state\windows-demo status
```

For production use, set backend_url to the HTTPS origin, disable allow_http_loopback, and configure your proxy to cap WebSocket messages and telemetry HTTP bodies. If a credential is revoked, issue a fresh one-time enrollment token and use a fresh dedicated state directory.

## Rerun live integration verification

Run this from the main workspace after both demos are running and the separate test Atlas URI is configured. Use the process variables from the setup above. The live test starts its own isolated HealOps backend. It creates and cleans up its own users, agents, registrations, and observations in the test database.

```powershell
$healopsTestTargets = @{
    hospital = @{
        base_url = 'http://127.0.0.1:8101'
        pid = $healopsHospitalProc.Id
        executable = $healopsHospitalProc.Path
        arguments = @('-m', 'hospital_app')
        log_path = Join-Path $healopsLab 'hospital-app\runtime\requests.jsonl'
    }
    inventory = @{
        base_url = 'http://127.0.0.1:8102'
        pid = $healopsInventoryProc.Id
        executable = $healopsInventoryProc.Path
        arguments = @('-m', 'inventory_app')
        log_path = Join-Path $healopsLab 'inventory-app\runtime\requests.jsonl'
    }
} | ConvertTo-Json -Depth 4
[IO.File]::WriteAllText((Join-Path $healopsWork 'phase-c-demos.json'), $healopsTestTargets, $healopsUtf8)
.\.venv\Scripts\python.exe -m pytest -q -m integration -rP
```
