function Invoke-MspRansomwareTriage {
    <#
    .SYNOPSIS
        Reads a file tree that may have been hit by ransomware and reports what it can prove: files whose content no longer matches their extension, double extensions, ransom notes, the burst of changes and the last clean time to restore from. It changes nothing.
    .DESCRIPTION
        For every file under -Path (reparse points are not followed) the triage looks for four things.
        EncryptedContent: a file with a document, image or text extension whose first bytes are not that format's signature and whose first -SampleBytes bytes have a Shannon entropy of at least 7.2 bits per byte (7.0 for text),
        read from the start of the file. A genuine .docx, .xlsx, .zip, .pdf, .jpg or .png is also high entropy but starts with its signature, so it is not flagged.
        DoubleExtension: a name such as report.docx.locked, a known extension followed by one the triage does not know.
        RansomNote: a file whose name matches one of -NotePattern and whose text (first 64 KB) holds at least two of decrypt, bitcoin, ransom, restore your files, private key, tor browser, pay.
        Burst: the busiest 10 minute window of last write times among the flagged files, with the first and last flagged write.
        A file smaller than 512 bytes has no usable entropy and is counted as TooSmall, never flagged on content. The verdict is Likely when at least 5 files are EncryptedContent, or one is and a ransom note exists; Possible
        when any indicator is present; None otherwise. RestorePoint is the earliest flagged write time: restore from the newest backup taken before it. NextSteps is the ordered containment list for the answer to a "users have encrypted files" call.
    .PARAMETER Path
        The folder to read (a file server share, a user profile, a test tree).
    .PARAMETER SampleBytes
        How many bytes from the start of a file are read for the signature and the entropy. 4096 by default.
    .PARAMETER NotePattern
        File name wildcards that count as a ransom note name.
    .PARAMETER MaxFiles
        Stops after this many files and says so (Truncated), so a huge share does not run for hours.
    .EXAMPLE
        Invoke-MspRansomwareTriage -Path D:\Shares\Finance | Select-Object Verdict, EncryptedContent, RestorePoint
    .OUTPUTS
        One result: Path, FilesScanned, TooSmall, EncryptedContent, DoubleExtension, RansomNotes, Flagged, SuspiciousExtensions, Burst, RestorePoint, Verdict, Truncated and NextSteps.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][ValidateScript({ Test-Path -LiteralPath $_ -PathType Container })][string]$Path,
        [ValidateRange(512, 1048576)][int]$SampleBytes = 4096,
        [string[]]$NotePattern = @('*decrypt*', '*recover*file*', '*restore*file*', '*readme*.txt', '*how_to*', '*ransom*', '*_help_*'),
        [ValidateRange(1, 5000000)][int]$MaxFiles = 200000
    )
    $signatures = @{
        '.docx' = '504B'; '.xlsx' = '504B'; '.pptx' = '504B'; '.zip' = '504B'
        '.pdf' = '25504446'; '.jpg' = 'FFD8FF'; '.jpeg' = 'FFD8FF'; '.png' = '89504E47'
    }
    $textExtensions = @('.txt', '.csv', '.log', '.json', '.xml', '.html', '.md', '.ini', '.sql')
    $known = @($signatures.Keys) + $textExtensions + @('.doc', '.xls', '.ppt', '.bak', '.mdb', '.accdb', '.vhdx', '.exe', '.dll', '.msg', '.pst', '.gif', '.mp4', '.mp3', '.7z', '.rar')
    $noteWords = @('decrypt', 'bitcoin', 'ransom', 'restore your files', 'private key', 'tor browser', 'pay')

    $entropyOf = {
        param([byte[]]$Bytes, [int]$Count)
        $counts = [int[]]::new(256)
        for ($i = 0; $i -lt $Count; $i++) { $counts[$Bytes[$i]]++ }
        $h = 0.0
        foreach ($c in $counts) {
            if ($c -gt 0) { $p = $c / $Count; $h -= $p * [math]::Log2($p) }
        }
        $h
    }

    $flagged = [System.Collections.Generic.List[object]]::new()
    $notes = [System.Collections.Generic.List[string]]::new()
    $suspicious = @{}
    $scanned = 0
    $tooSmall = 0
    $truncated = $false
    $stack = [System.Collections.Generic.Stack[string]]::new()
    $stack.Push((Resolve-Path -LiteralPath $Path).ProviderPath)
    while ($stack.Count -gt 0 -and -not $truncated) {
        $dir = $stack.Pop()
        foreach ($entry in Get-ChildItem -LiteralPath $dir -Force -ErrorAction SilentlyContinue) {
            if ($entry.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { continue }
            if ($entry.PSIsContainer) { $stack.Push($entry.FullName); continue }
            if ($scanned -ge $MaxFiles) { $truncated = $true; break }
            $scanned++
            $name = $entry.Name
            $ext = $entry.Extension.ToLowerInvariant()
            $reasons = [System.Collections.Generic.List[string]]::new()

            # a ransom note by name, confirmed by its words
            $noteName = $false
            foreach ($pattern in $NotePattern) { if ($name -like $pattern) { $noteName = $true; break } }
            if ($noteName -and $entry.Length -le 262144) {
                $text = ''
                try {
                    $fs = [System.IO.File]::Open($entry.FullName, 'Open', 'Read', 'ReadWrite')
                    try { $buf = [byte[]]::new([math]::Min(65536, [int]$entry.Length)); $n = $fs.Read($buf, 0, $buf.Length); $text = [System.Text.Encoding]::UTF8.GetString($buf, 0, $n).ToLowerInvariant() } finally { $fs.Dispose() }
                } catch { $text = '' }
                $hits = @($noteWords | Where-Object { $text.Contains($_) }).Count
                if ($hits -ge 2) { $notes.Add($entry.FullName); continue }
            }

            # a known extension followed by one the triage does not know
            $stem = [System.IO.Path]::GetFileNameWithoutExtension($name)
            $innerExt = [System.IO.Path]::GetExtension($stem).ToLowerInvariant()
            if ($innerExt -and ($known -contains $innerExt) -and $ext -and ($known -notcontains $ext)) {
                $reasons.Add('DoubleExtension')
                $suspicious[$ext] = 1 + [int]($suspicious[$ext])
            }

            # content that no longer matches the extension
            if ($signatures.ContainsKey($ext) -or $textExtensions -contains $ext -or $reasons.Count -gt 0) {
                $checkExt = if ($reasons.Count -gt 0) { $innerExt } else { $ext }
                if ($entry.Length -lt 512) { $tooSmall++ }
                else {
                    $buf = [byte[]]::new($SampleBytes)
                    $n = 0
                    try {
                        $fs = [System.IO.File]::Open($entry.FullName, 'Open', 'Read', 'ReadWrite')
                        try { $n = $fs.Read($buf, 0, $SampleBytes) } finally { $fs.Dispose() }
                    } catch { $n = 0 }
                    if ($n -ge 512) {
                        $hex = [System.BitConverter]::ToString($buf, 0, [math]::Min(4, $n)).Replace('-', '')
                        $isText = $textExtensions -contains $checkExt
                        $signatureOk = (-not $isText) -and $signatures.ContainsKey($checkExt) -and $hex.StartsWith($signatures[$checkExt])
                        $threshold = if ($isText) { 7.0 } else { 7.2 }
                        if (-not $signatureOk -and (& $entropyOf $buf $n) -ge $threshold) { $reasons.Add('EncryptedContent') }
                    }
                }
            }
            if ($reasons.Count -gt 0) {
                $flagged.Add([pscustomobject]@{ Path = $entry.FullName; Reasons = $reasons.ToArray(); LastWrite = $entry.LastWriteTimeUtc })
            }
        }
    }

    $encrypted = @($flagged | Where-Object { $_.Reasons -contains 'EncryptedContent' }).Count
    $double = @($flagged | Where-Object { $_.Reasons -contains 'DoubleExtension' }).Count
    $burst = $null
    $restorePoint = $null
    if ($flagged.Count -gt 0) {
        $times = @($flagged | ForEach-Object { $_.LastWrite } | Sort-Object)
        $restorePoint = $times[0]
        $best = 0
        $bestStart = 0
        $j = 0
        for ($i = 0; $i -lt $times.Count; $i++) {
            while (($times[$i] - $times[$j]).TotalMinutes -gt 10) { $j++ }
            if (($i - $j + 1) -gt $best) { $best = $i - $j + 1; $bestStart = $j }
        }
        $burst = [pscustomobject]@{ Files = $best; From = $times[$bestStart]; To = $times[$bestStart + $best - 1] }
    }
    $verdict = if ($encrypted -ge 5 -or ($encrypted -ge 1 -and $notes.Count -ge 1)) { 'Likely' } elseif ($flagged.Count -gt 0 -or $notes.Count -gt 0) { 'Possible' } else { 'None' }
    $restoreText = if ($restorePoint) { "restore from the newest backup taken before $($restorePoint.ToString("yyyy-MM-dd HH:mm 'UTC'"))" } else { 'no flagged write time, so no restore point is known' }
    $steps = @(
        'Isolate: take the affected machines and the file server off the network (unplug or disable the port, do not power off, memory may hold the key).'
        'Stop the spread: disable the affected user account and its sessions, and block the share or the SMB access the encrypting account used.'
        "Scope it: read what is encrypted and when it began (this report: $encrypted encrypted, $double renamed, $($notes.Count) ransom notes), and keep the notes and one sample file as evidence."
        "Protect the backups: check the newest backup is intact and offline or immutable, then $restoreText."
        'Escalate and record: tell the client contact and the senior engineer, open the incident ticket with the times, and start the restore only after the cause (the account or the machine) is closed.'
    )
    [pscustomobject]@{
        PSTypeName           = 'MspAutomation.RansomwareTriage'
        Path                 = (Resolve-Path -LiteralPath $Path).ProviderPath
        FilesScanned         = $scanned
        TooSmall             = $tooSmall
        EncryptedContent     = $encrypted
        DoubleExtension      = $double
        RansomNotes          = $notes.ToArray()
        Flagged              = $flagged.ToArray()
        SuspiciousExtensions = @($suspicious.GetEnumerator() | Sort-Object -Property Value -Descending | ForEach-Object { [pscustomobject]@{ Extension = $_.Key; Files = $_.Value } })
        Burst                = $burst
        RestorePoint         = $restorePoint
        Verdict              = $verdict
        Truncated            = $truncated
        NextSteps            = $steps
    }
}
