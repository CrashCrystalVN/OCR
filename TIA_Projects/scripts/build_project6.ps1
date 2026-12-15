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
foreach ($p in @($tia.Projects)) {
    Write-Host "Closing open project: $($p.Name)"
    $p.Close()
}

$projectRoot = "C:\Users\huy83\Downloads\OCR\TIA_Projects\Project6_BaiDoXeTuDong"
if (Test-Path $projectRoot) { Remove-Item -Path $projectRoot -Recurse -Force }
$project = $tia.Projects.Create([System.IO.DirectoryInfo](Split-Path $projectRoot -Parent), "Project6_BaiDoXeTuDong")
Write-Host "Created project: $($project.Path)"

$device = $project.Devices.CreateWithItem("OrderNumber:6ES7 214-1AG40-0XB0/V4.5", "PLC_1", "PLC_1")
$plcSoftware = Find-PlcSoftware $device.DeviceItems
Write-Host "Added CPU 1214C DC/DC/DC (V4.5)"

$tagTable = $plcSoftware.TagTableGroup.TagTables.Find("Default tag table")
$tags = @(
    @{ Name = "START";         Type = "Bool"; Addr = "%I0.0" },
    @{ Name = "STOP";          Type = "Bool"; Addr = "%I0.1" },
    @{ Name = "CBV1";          Type = "Bool"; Addr = "%I0.2" },
    @{ Name = "CBV2";          Type = "Bool"; Addr = "%I0.3" },
    @{ Name = "CBR1";          Type = "Bool"; Addr = "%I0.4" },
    @{ Name = "CBR2";          Type = "Bool"; Addr = "%I0.5" },
    @{ Name = "CTHTV_T";       Type = "Bool"; Addr = "%I0.6" },
    @{ Name = "CTHTV_D";       Type = "Bool"; Addr = "%I0.7" },
    @{ Name = "CTHTR_T";       Type = "Bool"; Addr = "%I1.0" },
    @{ Name = "CTHTR_D";       Type = "Bool"; Addr = "%I1.1" },
    @{ Name = "DCV_DONG";      Type = "Bool"; Addr = "%Q0.0" },
    @{ Name = "DCV_MO";        Type = "Bool"; Addr = "%Q0.1" },
    @{ Name = "DCR_DONG";      Type = "Bool"; Addr = "%Q0.2" },
    @{ Name = "DCR_MO";        Type = "Bool"; Addr = "%Q0.3" },
    @{ Name = "FULL";          Type = "Bool"; Addr = "%Q0.4" },
    @{ Name = "SYS_RUN";       Type = "Bool"; Addr = "%M0.0" },
    @{ Name = "EDGE_START";    Type = "Bool"; Addr = "%M0.1" },
    @{ Name = "PULSE_START";   Type = "Bool"; Addr = "%M0.2" },
    @{ Name = "EDGE_CBV2_NEG"; Type = "Bool"; Addr = "%M0.3" },
    @{ Name = "PULSE_XE_VAO";  Type = "Bool"; Addr = "%M0.4" },
    @{ Name = "EDGE_CBR2_NEG"; Type = "Bool"; Addr = "%M0.5" },
    @{ Name = "PULSE_XE_RA";   Type = "Bool"; Addr = "%M0.6" },
    @{ Name = "VAO_WAIT_2S";   Type = "Bool"; Addr = "%M0.7" },
    @{ Name = "DONE_VAO_2S";   Type = "Bool"; Addr = "%M1.0" },
    @{ Name = "RA_WAIT_2S";    Type = "Bool"; Addr = "%M1.1" },
    @{ Name = "DONE_RA_2S";    Type = "Bool"; Addr = "%M1.2" },
    @{ Name = "SO_XE";         Type = "Int";  Addr = "%MW10" }
)
foreach ($t in $tags) {
    $tagTable.Tags.Create($t.Name, $t.Type, $t.Addr) | Out-Null
}
Write-Host "Created $($tags.Count) PLC tags."

$xmlDir = "C:\Users\huy83\Downloads\OCR\TIA_Projects\scripts\xml_blocks_p6"
$blocks = $plcSoftware.BlockGroup.Blocks
foreach ($blk in @("FB_BaiDoXe", "FB_BaiDoXe_DB", "Main")) {
    $xmlPath = Join-Path $xmlDir "$blk.xml"
    Write-Host "Importing $blk..."
    $blocks.Import([System.IO.FileInfo]$xmlPath, [Siemens.Engineering.ImportOptions]::Override) | Out-Null
}

Write-Host "Compiling PLC_1..."
$compilable = Get-EngineeringService $plcSoftware ([Siemens.Engineering.Compiler.ICompilable])
$result = $compilable.Compile()
Write-Host "Compile State: $($result.State) | ErrorCount: $($result.ErrorCount) | WarningCount: $($result.WarningCount)"

$project.Save()
Write-Host "Project saved."

$fbBlock = $plcSoftware.BlockGroup.Blocks.Find("FB_BaiDoXe")
if ($fbBlock) {
    $fbBlock.ShowInEditor()
    Write-Host "Opened FB_BaiDoXe in TIA Portal editor."
}
