# Export every slide to PNG through PowerPoint itself.
#
# LibreOffice is not installed here, and it would only approximate the layout
# anyway. This renders through the exact engine the team opens the deck in, so
# what the QA pass sees is what they will see.
#
# Usage:  powershell -File scripts/deck/render_slides.ps1 [-OutDir <dir>]

param(
    [string]$Deck = (Join-Path (Get-Location) "docs\ppt-assets\Trinetra-SIH2026-Idea-Presentation.pptx"),
    [string]$OutDir = (Join-Path (Get-Location) "docs\ppt-assets\render")
)

if (-not (Test-Path $OutDir)) { New-Item -ItemType Directory -Force -Path $OutDir | Out-Null }
Get-ChildItem "$OutDir\slide-*.png" -ErrorAction SilentlyContinue | Remove-Item -Force

$ppt = New-Object -ComObject PowerPoint.Application
try {
    $pres = $ppt.Presentations.Open((Resolve-Path $Deck).Path, $true, $false, $false)
    foreach ($i in 1..$pres.Slides.Count) {
        $pres.Slides.Item($i).Export("$OutDir\slide-$i.png", "PNG", 2000, 1125)
        Write-Output "exported slide $i"
    }
    $pres.Close()
} finally {
    $ppt.Quit()
    [System.Runtime.InteropServices.Marshal]::ReleaseComObject($ppt) | Out-Null
}
