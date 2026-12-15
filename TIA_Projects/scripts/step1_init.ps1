$ErrorActionPreference = "Stop"
[System.Reflection.Assembly]::LoadFrom("C:\Program Files\Siemens\Automation\Portal V17\PublicAPI\V17\Siemens.Engineering.dll") | Out-Null

$procs = [Siemens.Engineering.TiaPortal]::GetProcesses()
if ($procs.Count -gt 0) {
    Write-Host "Attaching to TIA Portal PID $($procs[0].Id)..."
    $tia = $procs[0].Attach()
} else {
    Write-Host "Starting new TIA Portal V17 instance..."
    $tia = New-Object Siemens.Engineering.TiaPortal([Siemens.Engineering.TiaPortalMode]::WithUserInterface)
}

Write-Host "Connected! Open projects: $($tia.Projects.Count)"
foreach ($p in @($tia.Projects)) {
    Write-Host "Closing open project: $($p.Name)"
    $p.Close()
}

$projectRoot = "C:\Users\huy83\Downloads\OCR\TIA_Projects\Project7_PhanLoaiSanPham"
if (Test-Path $projectRoot) {
    Remove-Item -Path $projectRoot -Recurse -Force
}
New-Item -ItemType Directory -Path (Split-Path $projectRoot -Parent) -Force | Out-Null

$project = $tia.Projects.Create([System.IO.DirectoryInfo](Split-Path $projectRoot -Parent), "Project7_PhanLoaiSanPham")
Write-Host "Created project: $($project.Path)"

$versions = @("V4.5", "V4.4", "V4.2")
$device = $null
foreach ($ver in $versions) {
    try {
        $order = "OrderNumber:6ES7 214-1AG40-0XB0/$ver"
        Write-Host "Trying $order..."
        $device = $project.Devices.CreateWithItem($order, "PLC_1", "PLC_1")
        Write-Host "Added CPU 1214C DC/DC/DC ($ver)"
        break
    } catch {
        Write-Host "Version $ver failed: $($_.Exception.Message)"
    }
}
if (-not $device) {
    throw "Could not create CPU 1214C DC/DC/DC with V4.5, V4.4, or V4.2"
}

function Find-PlcSoftware($items) {
    foreach ($item in $items) {
        $sc = $item.GetService([Siemens.Engineering.HW.Features.SoftwareContainer])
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

$plcSoftware = Find-PlcSoftware $device.DeviceItems
if (-not $plcSoftware) {
    throw "Could not find PlcSoftware on PLC_1"
}
Write-Host "Found PlcSoftware: $($plcSoftware.Name)"

# Export default Main OB1 to inspect exact V17 SimaticML schema
$exportDir = "C:\Users\huy83\Downloads\OCR\TIA_Projects\scripts\export_ref"
New-Item -ItemType Directory -Path $exportDir -Force | Out-Null
$mainBlock = $plcSoftware.BlockGroup.Blocks.Find("Main")
$mainXmlPath = Join-Path $exportDir "Main.xml"
if (Test-Path $mainXmlPath) { Remove-Item $mainXmlPath -Force }
$mainBlock.Export([System.IO.FileInfo]$mainXmlPath, [Siemens.Engineering.ExportOptions]::WithDefaults)
Write-Host "Exported reference Main.xml to $mainXmlPath"

$project.Save()
Write-Host "Project saved."
