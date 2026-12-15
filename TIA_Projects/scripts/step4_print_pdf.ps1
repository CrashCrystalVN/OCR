$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$pdfPath = "C:\Users\huy83\Downloads\OCR\TIA_Projects\Project7_PhanLoaiSanPham\Project7_PhanLoaiSanPham.pdf"
if (Test-Path $pdfPath) { Remove-Item $pdfPath -Force }

$tiaProc = Get-Process -Name "Siemens.Automation.Portal" | Select-Object -First 1
if (-not $tiaProc) { throw "TIA Portal process not found." }

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Win32 {
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
}
"@

[Win32]::ShowWindow($tiaProc.MainWindowHandle, 9) | Out-Null
[Win32]::SetForegroundWindow($tiaProc.MainWindowHandle) | Out-Null
Start-Sleep -Milliseconds 800

[System.Windows.Forms.SendKeys]::SendWait("^p")
Start-Sleep -Seconds 2

# Wait for Print dialog or Save Print Output As dialog
$root = [System.Windows.Automation.AutomationElement]::RootElement
$tiaWin = $root.FindFirst(
    [System.Windows.Automation.TreeScope]::Children,
    (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ProcessIdProperty, $tiaProc.Id))
)

if ($tiaWin) {
    # Press Enter to confirm Print in TIA Portal Print dialog
    [System.Windows.Forms.SendKeys]::SendWait("{ENTER}")
    Start-Sleep -Seconds 2
}

# Look for "Save Print Output As" dialog
$saveDlg = $null
for ($i = 0; $i -lt 10; $i++) {
    $saveDlg = $root.FindFirst(
        [System.Windows.Automation.TreeScope]::Descendants,
        (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, "Save Print Output As"))
    )
    if ($saveDlg) { break }
    Start-Sleep -Milliseconds 500
}

if ($saveDlg) {
    $saveDlg.SetFocus()
    Start-Sleep -Milliseconds 300
    [System.Windows.Forms.SendKeys]::SendWait($pdfPath)
    Start-Sleep -Milliseconds 300
    [System.Windows.Forms.SendKeys]::SendWait("{ENTER}")
    Start-Sleep -Seconds 3
    if (Test-Path $pdfPath) {
        $size = (Get-Item $pdfPath).Length
        Write-Host "PDF_EXPORTED: $pdfPath ($size bytes)"
    } else {
        Write-Host "PDF_NOT_CREATED"
    }
} else {
    Write-Host "SAVE_DIALOG_NOT_FOUND"
}
