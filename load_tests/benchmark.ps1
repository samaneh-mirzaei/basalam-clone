# Dot-source from the repository root: . .\load_tests\benchmark.ps1
function Invoke-BasalamBenchmark {
    param(
        [Parameter(Mandatory)][ValidateSet('register','anonymous','registered','shopping','campaign','mix','catalog','products','product-detail','categories','shops','account','login','product-variants','product-search','category-detail','shop-detail','order-detail','catalog-cache')][string]$Scenario,
        [Parameter(Mandatory)][ValidateSet(10,100,400,1000)][int]$Users,
        [ValidateRange(1,3)][int]$Repeat = 1,
        [string]$Variant = 'all',
        [string]$Fixtures,
        [switch]$Writes,
        [switch]$ContinueOnWarmupFailure
    )
    $ErrorActionPreference = 'Stop'
    if ($database -notin @('basalam_loadtest','basalam_loadtest_100k')) { throw 'Set $database to the selected disposable database.' }
    if (-not $sessionRoot -or -not $env:BASE_URL -or -not $env:BASALAM_DATABASE_URL) { throw 'Set $sessionRoot, BASE_URL and BASALAM_DATABASE_URL first.' }
    if ($Writes -and $Scenario -notin @('shopping','campaign','mix')) { throw 'Use -Writes only with shopping, campaign, or mix.' }
    $enabledWrites = $false
    foreach ($flag in @('LOAD_TEST_ENABLE_CART_WRITES','LOAD_TEST_ENABLE_CHECKOUT','LOAD_TEST_UNCAPPED_CHECKOUT')) {
        if (@('yes','true','1') -contains [Environment]::GetEnvironmentVariable($flag)) { $enabledWrites = $true }
    }
    if (-not $Writes -and $enabledWrites) { throw 'Clear write flags or explicitly use -Writes.' }
    $appPython = (Resolve-Path '.\.venv\Scripts\python.exe').Path
    $locustPython = (Resolve-Path '.\load_tests\.venv\Scripts\python.exe').Path
    Invoke-RestMethod "$env:BASE_URL/ready" | Out-Null
    $warmUp = if ($Scenario -eq 'register' -or $Writes) { '0s' } else { '120s' }
    $mode = if ($Writes) { 'writes' } else { 'default' }
    if ($Scenario -eq 'product-variants') { $mode += '-' + $Variant }
    $runFolder = Join-Path $sessionRoot ('{0}-{1}\users-{2}\repeat-{3:D2}' -f $Scenario,$mode,$Users,$Repeat)
    if (Test-Path -LiteralPath $runFolder) { throw "Output already exists: $runFolder" }
    New-Item -ItemType Directory -Path $runFolder -Force | Out-Null
    $runFolder = (Resolve-Path -LiteralPath $runFolder).Path
    $env:LOAD_TEST_REPORT_DIR = Join-Path $runFolder 'locust'
    $metricsFolder = Join-Path $runFolder 'metrics'
    $stopFile = Join-Path $runFolder 'monitor.stop'
    $monitorArgs = @('-m','load_tests.capture_benchmark','monitor','--database',$database,
        '--seconds','86400','--interval','2','--stop-file',('"{0}"' -f $stopFile),'--output',('"{0}"' -f $metricsFolder))
    $monitor = $null
    $testExit = -1
    try {
        $monitor = Start-Process -FilePath $appPython -ArgumentList $monitorArgs -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput "$runFolder\monitor.stdout.log" -RedirectStandardError "$runFolder\monitor.stderr.log"
        # Windows PowerShell loses redirected process exit codes unless its handle is retained.
        $null = $monitor.Handle
        $deadline = [DateTime]::UtcNow.AddSeconds(15)
        while (-not (Test-Path -LiteralPath "$metricsFolder\io-before.json")) {
            $monitor.Refresh()
            if ($monitor.HasExited) { Get-Content "$runFolder\monitor.stderr.log"; throw 'Monitoring failed to start.' }
            if ([DateTime]::UtcNow -gt $deadline) { throw 'Monitoring startup timed out.' }
            Start-Sleep -Milliseconds 100
        }
        $runArgs = @('-m','load_tests.run','--host',$env:BASE_URL,'--profile','baseline',
            '--scenario',$Scenario,'--users',"$Users",'--spawn-rate','10','--run-time','8m',
            '--warm-up',$warmUp,'--random-seed','42')
        if ($Scenario -eq 'product-variants') { $runArgs += @('--variant', $Variant) }
        if ($Fixtures) { $runArgs += @('--fixtures', $Fixtures) }
        if ($ContinueOnWarmupFailure) { $runArgs += '--continue-on-warmup-failure' }
        & $locustPython @runArgs
        $testExit = $LASTEXITCODE
    }
    finally {
        if ($null -ne $monitor) {
            [System.IO.File]::WriteAllText($stopFile, 'stop')
            if (-not $monitor.WaitForExit(15000)) { throw "Monitor shutdown timed out. Inspect PID $($monitor.Id) and $runFolder; the collector was not forcibly killed." }
            $monitor.Refresh()
            if ($null -eq $monitor.ExitCode) { throw "Could not read monitor exit status. Inspect logs in $runFolder" }
            if ($monitor.ExitCode -ne 0) { Get-Content "$runFolder\monitor.stderr.log"; throw "Monitoring failed. Inspect: $runFolder" }
        }
    }
    Write-Host "Reports saved to: $runFolder"
    $global:LASTEXITCODE = $testExit
    if ($testExit -ne 0) {
        if ($ContinueOnWarmupFailure -and $testExit -eq 1) {
            Write-Warning 'Request failures or a Locust error were recorded. Check phase exit codes in the report JSON; this is not an error-free run.'
        }
        else { throw 'Locust failed or aborted. Inspect reports before increasing load.' }
    }
}
