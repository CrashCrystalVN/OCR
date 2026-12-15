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
if (-not $project) {
    throw "Project7_PhanLoaiSanPham is not open!"
}
Write-Host "Using open project: $($project.Path)"

$device = $project.Devices | Select-Object -First 1
$plcSoftware = Find-PlcSoftware $device.DeviceItems
if (-not $plcSoftware) {
    throw "Could not find PlcSoftware on $($device.Name)"
}
Write-Host "Found PlcSoftware: $($plcSoftware.Name)"

$exportDir = "C:\Users\huy83\Downloads\OCR\TIA_Projects\scripts\export_ref"
New-Item -ItemType Directory -Path $exportDir -Force | Out-Null
$mainBlock = $plcSoftware.BlockGroup.Blocks.Find("Main")
$mainXmlPath = Join-Path $exportDir "Main.xml"
if (Test-Path $mainXmlPath) { Remove-Item $mainXmlPath -Force }
$mainBlock.Export([System.IO.FileInfo]$mainXmlPath, [Siemens.Engineering.ExportOptions]::WithDefaults)
Write-Host "Exported reference Main.xml to $mainXmlPath"

$project.Save()
Write-Host "Project saved."
