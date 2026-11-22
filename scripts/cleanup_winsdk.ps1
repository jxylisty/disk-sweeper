# Remove leftover Windows SDK / UCRT MSI components.
# Each entry in the registry under Uninstall is an MSI product with a ProductCode (PSChildName).
# msiexec /x{CODE} /qn /norestart removes one; we loop and log results.
$ErrorActionPreference = "Continue"
$log = "D:\Projects\disk-sweeper\logs\sdk_cleanup.log"
Start-Transcript -Path $log -Force | Out-Null

$paths = @(
  'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
  'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
)
$targets = Get-ItemProperty $paths -EA SilentlyContinue | Where-Object {
  $_.DisplayName -match '^(Windows SDK|Universal CRT|Windows App Certification Kit|X64 Debuggers And Tools)'
}
Write-Output ("Found " + @($targets).Count + " components to remove")

$ok = 0; $fail = 0
foreach ($t in $targets) {
  $code = $t.PSChildName
  $name = $t.DisplayName
  if ($code -notmatch '^\{[0-9A-Fa-f\-]{36}\}$') {
    Write-Output ("SKIP (not MSI): " + $name + " code=" + $code)
    continue
  }
  $p = Start-Process msiexec.exe -ArgumentList "/x$code","/qn","/norestart" -Wait -PassThru -NoNewWindow
  if ($p.ExitCode -eq 0 -or $p.ExitCode -eq 1605 -or $p.ExitCode -eq 3010) {
    Write-Output ("OK   [" + $p.ExitCode + "] " + $name)
    $ok++
  } else {
    Write-Output ("FAIL [" + $p.ExitCode + "] " + $name)
    $fail++
  }
}
Write-Output ("Done. removed=$ok failed=$fail")
Stop-Transcript | Out-Null
