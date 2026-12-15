$ErrorActionPreference = "Stop"
[System.Reflection.Assembly]::LoadFrom("C:\Program Files\Siemens\Automation\Portal V17\PublicAPI\V17\Siemens.Engineering.dll") | Out-Null

function Get-EngineeringService($obj, [type]$serviceType) {
    $method = $obj.GetType().GetMethods() | Where-Object { $_.Name -eq "GetService" -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 0 } | Select-Object -First 1
    if (-not $method) { return $null }
    $genericMethod = $method.MakeGenericMethod($serviceType)
    return $genericMethod.Invoke($obj, $null)
}

function Find-PlcSoftware($items) {
    foreach ($item in $items) {
        $sc = Get-EngineeringService $item ([Siemens.Engineering.HW.Features.SoftwareContainer])
        if ($sc -and $sc.Software -is [Siemens.Engineering.SW.PlcSoftware]) {
            return $sc.Software
        }
        if ($item.DeviceItems.Count -gt 0) {
            $found = Find-PlcSoftware $item.DeviceItems
            if ($found) { return $found }
        }
    }
    return $null
}

$procs = [Siemens.Engineering.TiaPortal]::GetProcesses()
$tia = $procs[0].Attach()
$project = $tia.Projects | Where-Object { $_.Name -eq "Project7_PhanLoaiSanPham" } | Select-Object -First 1
$device = $project.Devices | Select-Object -First 1
$plcSoftware = Find-PlcSoftware $device.DeviceItems

$tagTable = $plcSoftware.TagTableGroup.TagTables.Find("Default tag table")
if (-not $tagTable) {
    throw "Default tag table not found!"
}

$tags = @(
    @{ Name = "START";          Type = "Bool"; Addr = "%I0.0" },
    @{ Name = "STOP";           Type = "Bool"; Addr = "%I0.1" },
    @{ Name = "CB_XANH";        Type = "Bool"; Addr = "%I0.2" },
    @{ Name = "CB_DO";          Type = "Bool"; Addr = "%I0.3" },
    @{ Name = "BANG_TAI";       Type = "Bool"; Addr = "%Q0.0" },
    @{ Name = "XILANH_1";       Type = "Bool"; Addr = "%Q0.1" },
    @{ Name = "XILANH_2";       Type = "Bool"; Addr = "%Q0.2" },
    @{ Name = "SYS_RUN";        Type = "Bool"; Addr = "%M0.0" },
    @{ Name = "CHU_TRINH_XANH"; Type = "Bool"; Addr = "%M0.1" },
    @{ Name = "CHU_TRINH_DO";   Type = "Bool"; Addr = "%M0.2" },
    @{ Name = "DUNG_CHENH_LECH";Type = "Bool"; Addr = "%M0.3" },
    @{ Name = "EDGE_START";     Type = "Bool"; Addr = "%M0.4" },
    @{ Name = "EDGE_XANH";      Type = "Bool"; Addr = "%M0.5" },
    @{ Name = "EDGE_DO";        Type = "Bool"; Addr = "%M0.6" },
    @{ Name = "PULSE_START";    Type = "Bool"; Addr = "%M0.7" },
    @{ Name = "PULSE_XANH";     Type = "Bool"; Addr = "%M1.0" },
    @{ Name = "PULSE_DO";       Type = "Bool"; Addr = "%M1.1" },
    @{ Name = "DONE_XANH_5S";   Type = "Bool"; Addr = "%M1.2" },
    @{ Name = "DONE_XL1_3S";    Type = "Bool"; Addr = "%M1.3" },
    @{ Name = "DONE_DO_5S";     Type = "Bool"; Addr = "%M1.4" },
    @{ Name = "DONE_XL2_3S";    Type = "Bool"; Addr = "%M1.5" },
    @{ Name = "COUNT_XANH";     Type = "Int";  Addr = "%MW10" },
    @{ Name = "COUNT_DO";       Type = "Int";  Addr = "%MW12" },
    @{ Name = "HIEU_XANH_DO";   Type = "Int";  Addr = "%MW14" }
)

foreach ($t in $tags) {
    $existing = $tagTable.Tags.Find($t.Name)
    if (-not $existing) {
        $tagTable.Tags.Create($t.Name, $t.Type, $t.Addr) | Out-Null
        Write-Host "Created tag: $($t.Name) ($($t.Type)) @ $($t.Addr)"
    } else {
        Write-Host "Tag already exists: $($t.Name)"
    }
}

$project.Save()
Write-Host "All $($tags.Count) tags ready and project saved."
