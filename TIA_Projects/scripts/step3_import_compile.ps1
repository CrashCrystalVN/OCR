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

$xmlDir = "C:\Users\huy83\Downloads\OCR\TIA_Projects\scripts\xml_blocks"
$blocks = $plcSoftware.BlockGroup.Blocks

foreach ($blk in @("FB_PhanLoai", "FB_PhanLoai_DB", "Main")) {
    $xmlPath = Join-Path $xmlDir "$blk.xml"
    Write-Host "Importing $blk..."
    $blocks.Import([System.IO.FileInfo]$xmlPath, [Siemens.Engineering.ImportOptions]::Override) | Out-Null
}

Write-Host "Compiling PLC_1..."
$compilable = Get-EngineeringService $plcSoftware ([Siemens.Engineering.Compiler.ICompilable])
$result = $compilable.Compile()

Write-Host "Compile State: $($result.State)"
Write-Host "ErrorCount: $($result.ErrorCount) | WarningCount: $($result.WarningCount)"

function Print-CompilerMessages($messages, $indent = "") {
    foreach ($m in $messages) {
        if ($m.Description) {
            Write-Host "$indent[$($m.State)] $($m.Description)"
        }
        if ($m.Messages.Count -gt 0) {
            Print-CompilerMessages $m.Messages "$indent  "
        }
    }
}
Print-CompilerMessages $result.Messages

$project.Save()
Write-Host "Project saved."

$fbBlock = $plcSoftware.BlockGroup.Blocks.Find("FB_PhanLoai")
if ($fbBlock) {
    $fbBlock.ShowInEditor()
    Write-Host "Opened FB_PhanLoai in TIA Portal editor."
}
