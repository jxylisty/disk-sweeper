# Fix pagefile v2: disable auto-manage + fixed 4096-16384 MB on C: via registry.
# Registry value PagingFiles is the authoritative store; "C:\pagefile.sys 4096 16384" = fixed size.
$ErrorActionPreference = "Stop"
$log = "D:\Projects\disk-sweeper\logs\pagefile_fix.log"
Start-Transcript -Path $log -Force -Append
try {
    $key = "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management"
    $old = (Get-ItemProperty -Path $key -Name PagingFiles).PagingFiles
    Write-Output ("Before PagingFiles: " + ($old -join ' | '))

    $cs = Get-CimInstance Win32_ComputerSystem
    Write-Output ("Before AutomaticManagedPagefile: " + $cs.AutomaticManagedPagefile)
    $cs | Set-CimInstance -Property @{AutomaticManagedPagefile = $false}
    Write-Output ("After  AutomaticManagedPagefile: " + (Get-CimInstance Win32_ComputerSystem).AutomaticManagedPagefile)

    Set-ItemProperty -Path $key -Name PagingFiles -Value @("C:\pagefile.sys 4096 16384") -Type MultiString
    $new = (Get-ItemProperty -Path $key -Name PagingFiles).PagingFiles
    Write-Output ("After PagingFiles: " + ($new -join ' | '))
    if ($new -contains "C:\pagefile.sys 4096 16384") {
        Write-Output "OK - fixed 4096-16384 MB on C:, effective after reboot"
    } else {
        Write-Output "ERROR: value did not stick"
        exit 1
    }
} catch {
    Write-Output ("ERROR: " + $_.Exception.Message)
    exit 1
} finally {
    Stop-Transcript
}
