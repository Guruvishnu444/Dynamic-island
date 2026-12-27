"""Windows Runtime session helper embedded for the PowerShell fallback."""

from __future__ import annotations

_PS_SMTC_HELPER = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$mode = [string]$ExecutionContext.SessionState.LanguageMode
if ($mode -eq 'ConstrainedLanguage') {
    Write-Output ('{"ok":false,"reason":"ConstrainedLanguage"}')
    exit 2
}

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and
    $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
$asTaskAction = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and
    $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'
})[0]

Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.MediaPlaybackAutoRepeatMode,Windows.Media,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.DataReader,Windows.Storage.Streams,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.IRandomAccessStreamWithContentType,Windows.Storage.Streams,ContentType=WindowsRuntime] | Out-Null

$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
Write-Output ('{"ok":true,"event":"ready","mode":"' + $mode + '"}')

$selectedSid = ''
$lastArtKey = ''
$script:artRetryKey = ''
$script:artRetryCount = 0
$script:artRetryTimes = @()
$paused = $false
$lastSig = ''
$readTask = $null

Function Emit-Snapshot([bool]$force) {
    $sessions = @($mgr.GetSessions())
    $sids = @()
    $map = @{}
    $idx = 0
    foreach ($s in $sessions) {
        $aumid = $s.SourceAppUserModelId
        if (-not $aumid) { $aumid = "session_$idx" }
        $sid = if ($map.ContainsKey($aumid)) { "$aumid#$idx" } else { $aumid }
        $map[$sid] = $s
        $sids += $sid
        $idx++
    }
    if ($sids.Count -eq 0) {
        if ($force -or $script:lastSig -ne 'EMPTY') {
            $script:lastSig = 'EMPTY'
            $obj = @{ ok = $true; event = 'snap'; empty = $true }
            Write-Output ($obj | ConvertTo-Json -Compress)
        }
        return
    }
    if (-not $script:selectedSid -or -not $map.ContainsKey($script:selectedSid)) {
        $cur = $mgr.GetCurrentSession()
        if ($cur) {
            $ca = $cur.SourceAppUserModelId
            $match = $sids | Where-Object { $_.StartsWith($ca) } | Select-Object -First 1
            $script:selectedSid = if ($match) { $match } else { $sids[0] }
        } else {
            $script:selectedSid = $sids[0]
        }
    }
    $sess = $map[$script:selectedSid]
    $aumid = $sess.SourceAppUserModelId
    if (-not $aumid) { $aumid = $script:selectedSid }
    $info = $sess.GetPlaybackInfo()
    $tl = $sess.GetTimelineProperties()
    $props = $null
    try {
        $props = Await ($sess.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
    } catch { $props = $null }

    $title = if ($props -and $props.Title) { $props.Title.Trim() } else { '' }
    $artist = if ($props -and $props.Artist) { $props.Artist.Trim() } else { '' }
    $album = if ($props -and $props.AlbumTitle) { $props.AlbumTitle.Trim() } else { '' }
    $status = if ($info -and $info.PlaybackStatus) { $info.PlaybackStatus.ToString().ToUpper() } else { 'CLOSED' }
    $pos = if ($tl -and $tl.Position) { [Math]::Max(0.0, $tl.Position.TotalSeconds) } else { 0.0 }
    $dur = if ($tl -and $tl.EndTime) { [Math]::Max(0.0, $tl.EndTime.TotalSeconds) } else { 0.0 }
    $controls = if ($info) { $info.Controls } else { $null }
    $rep = if ($info -and $info.AutoRepeatMode) { $info.AutoRepeatMode.ToString().ToUpper() } else { 'NONE' }
    $shuf = if ($info -and $info.IsShuffleActive) { [bool]$info.IsShuffleActive } else { $false }
    $artKey = if ($title -or $artist) { "$aumid|$title|$artist|$album" } else { '' }

    $now = [Environment]::TickCount64
    if ($artKey -ne $script:artRetryKey) {
        $script:artRetryKey = $artKey
        $script:artRetryCount = 0
        $script:artRetryTimes = if ($artKey) { @(($now + 300), ($now + 1000), ($now + 2500)) } else { @() }
    }
    $artRetryDue = $false
    if ($artKey) {
        $artRetryDue = $script:artRetryCount -eq 0
        if ($script:artRetryCount -gt 0 -and $script:artRetryCount -le 3) {
            $artRetryDue = $now -ge $script:artRetryTimes[$script:artRetryCount - 1]
        }
    }

    $sig = "$($script:selectedSid)|$status|$title|$artist|$album|$([int]$pos)|$([int]$dur)|$shuf|$rep|$($sids.Count)"
    if (-not $force -and $sig -eq $script:lastSig -and -not $artRetryDue) {
        return
    }
    $script:lastSig = $sig

    $artBytes = $null
    if ($artRetryDue -and $props -and $props.Thumbnail -and $artKey -and $artKey -ne $script:lastArtKey) {
        try {
            $stream = Await ($props.Thumbnail.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
            $sz = [int]$stream.Size
            if ($sz -gt 0 -and $sz -le 5242880) {
                $reader = [Windows.Storage.Streams.DataReader]::new($stream.GetInputStreamAt(0))
                $loaded = Await ($reader.LoadAsync([uint32]$sz)) ([uint32])
                if ($loaded -eq $sz) {
                    $artBytes = New-Object byte[] $loaded
                    $reader.ReadBytes($artBytes)
                }
                $reader.Dispose()
            }
            $stream.Dispose()
        } catch {}
    }
    if ($artKey -and $artRetryDue -and $script:artRetryCount -lt 4) { $script:artRetryCount++ }
    $artB64 = if ($artBytes) { [Convert]::ToBase64String($artBytes) } else { '' }
    $artChunkSize = 49152
    $artChunkCount = if ($artB64) { [int][Math]::Ceiling($artB64.Length / $artChunkSize) } else { 0 }

    $obj = @{
        ok = $true
        event = 'snap'
        sid = $script:selectedSid
        aumid = $aumid
        title = $title
        artist = $artist
        album = $album
        status = $status
        pos = $pos
        dur = $dur
        can_pp = [bool]($controls -and ($controls.IsPlayPauseToggleEnabled -or $controls.IsPlayEnabled -or $controls.IsPauseEnabled))
        can_next = [bool]($controls -and $controls.IsNextEnabled)
        can_prev = [bool]($controls -and $controls.IsPreviousEnabled)
        can_seek = [bool]($controls -and $controls.IsPlaybackPositionEnabled -and $dur -gt 0)
        can_shuf = [bool]($controls -and $controls.IsShuffleEnabled)
        can_rep = [bool]($controls -and $controls.IsRepeatEnabled)
        shuf = $shuf
        rep = $rep
        art_key = $artKey
        art_byte_count = if ($artBytes) { $artBytes.Length } else { 0 }
        art_chunk_count = $artChunkCount
        sessions = $sids
    }
    Write-Output ($obj | ConvertTo-Json -Compress)
    for ($chunkIndex = 0; $chunkIndex -lt $artChunkCount; $chunkIndex++) {
        $start = $chunkIndex * $artChunkSize
        $length = [Math]::Min($artChunkSize, $artB64.Length - $start)
        $chunk = $artB64.Substring($start, $length)
        $chunkObj = @{ ok = $true; event = 'art_chunk'; key = $artKey; data = $chunk }
        Write-Output ($chunkObj | ConvertTo-Json -Compress)
    }
}

Emit-Snapshot $true
while ($true) {
    if ($null -eq $readTask) {
        $readTask = [Console]::In.ReadLineAsync()
    }
    $waitMs = if ($paused) { 2500 } elseif ($script:lastSig -eq 'EMPTY') { 2000 } else { 900 }
    if ($script:artRetryKey -and $script:artRetryCount -gt 0 -and $script:artRetryCount -le 3) {
        $retryIn = [int][Math]::Max(1, $script:artRetryTimes[$script:artRetryCount - 1] - [Environment]::TickCount64)
        $waitMs = [Math]::Min($waitMs, $retryIn)
    }
    if ($readTask.Wait($waitMs)) {
        $line = $readTask.Result
        $readTask = $null
        if ($null -eq $line) { break }
        $line = $line.Trim()
        if (-not $line) { continue }
        try {
            $cmd = $line | ConvertFrom-Json
            if ($cmd.cmd -eq 'quit') { break }
            if ($cmd.cmd -eq 'pause') { $paused = $true; continue }
            if ($cmd.cmd -eq 'resume') { $paused = $false; Emit-Snapshot $true; continue }
            if ($cmd.cmd -eq 'art_ok' -and $cmd.key) {
                $script:lastArtKey = [string]$cmd.key
                if ($script:artRetryKey -eq $script:lastArtKey) { $script:artRetryCount = 4 }
                continue
            }
            if ($cmd.cmd -eq 'select' -and $cmd.sid) {
                $script:selectedSid = [string]$cmd.sid
                Emit-Snapshot $true
                continue
            }
            $sessions = @($mgr.GetSessions())
            $target = $sessions | Where-Object { $_.SourceAppUserModelId -eq $script:selectedSid } | Select-Object -First 1
            if (-not $target) { $target = $mgr.GetCurrentSession() }
            if ($target) {
                if ($cmd.cmd -eq 'play_pause') { Await ($target.TryTogglePlayPauseAsync()) ([bool]) | Out-Null }
                elseif ($cmd.cmd -eq 'next') { Await ($target.TrySkipNextAsync()) ([bool]) | Out-Null }
                elseif ($cmd.cmd -eq 'prev') { Await ($target.TrySkipPreviousAsync()) ([bool]) | Out-Null }
                elseif ($cmd.cmd -eq 'seek') {
                    $ticks = [long]([double]$cmd.arg * 10000000.0)
                    Await ($target.TryChangePlaybackPositionAsync($ticks)) ([bool]) | Out-Null
                }
                elseif ($cmd.cmd -eq 'shuffle') {
                    $curS = [bool]$target.GetPlaybackInfo().IsShuffleActive
                    Await ($target.TryChangeShuffleActiveAsync(-not $curS)) ([bool]) | Out-Null
                }
                elseif ($cmd.cmd -eq 'repeat') {
                    $curR = $target.GetPlaybackInfo().AutoRepeatMode.ToString().ToUpper()
                    $nextR = switch ($curR) {
                        'NONE' { [Windows.Media.MediaPlaybackAutoRepeatMode]::List; break }
                        'LIST' { [Windows.Media.MediaPlaybackAutoRepeatMode]::Track; break }
                        default { [Windows.Media.MediaPlaybackAutoRepeatMode]::None; break }
                    }
                    Await ($target.TryChangeAutoRepeatModeAsync($nextR)) ([bool]) | Out-Null
                }
            }
            Emit-Snapshot $true
        } catch {}
    } else {
        if (-not $paused) { Emit-Snapshot $false }
    }
}
"""
