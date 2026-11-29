#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# The pure parts of the Windows lab (msp-powershell/lab): reading and refusing lab.json, the seed users CSV and its hash, the drift comparison and completion report, the unattended-setup answer file,
# the QEMU command line and the reading of the QEMU monitor. None of it needs Windows or a virtual machine, so it runs in the Linux CI job. What needs the guest (the domain, DNS, DHCP, GPOs, the executor)
# is tested by lab/tests/*.Vm.Tests.ps1 against the running guest, locally only.

BeforeAll {
    $script:lab = Join-Path $PSScriptRoot '../lab'
    . (Join-Path $script:lab 'WindowsLab.Lib.ps1')
    $script:configPath = Join-Path $script:lab 'data/lab.json'
    $script:csvPath = Join-Path $script:lab 'data/lab_users.csv'
    $script:config = Read-LabConfig -Path $script:configPath
    $script:labName = 'LABDC01'; $script:badName = 'bad name'; $script:longName = 'ABCDEFGHIJKLMNOP'; $script:okName = 'OKNAME'

    # A copy of lab.json with one change applied, written to a temp file, and what Read-LabConfig says about it.
    function Get-ConfigOutcome([scriptblock]$Change) {
        $copy = Get-Content -LiteralPath $script:configPath -Raw | ConvertFrom-Json
        & $Change $copy
        $file = Join-Path ([System.IO.Path]::GetTempPath()) ('lab-{0}.json' -f [guid]::NewGuid().ToString('N'))
        try {
            Set-Content -LiteralPath $file -Value ($copy | ConvertTo-Json -Depth 12) -Encoding utf8
            try { $null = Read-LabConfig -Path $file; 'accepted' } catch { $_.Exception.Message }
        }
        finally { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
    }
    function Get-CsvOutcome([string]$Text) {
        $file = Join-Path ([System.IO.Path]::GetTempPath()) ('users-{0}.csv' -f [guid]::NewGuid().ToString('N'))
        try {
            Set-Content -LiteralPath $file -Value $Text -Encoding utf8
            try { @(Read-LabUserCsv -Path $file -Config $script:config).Count } catch { $_.Exception.Message }
        }
        finally { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
    }
    function Get-PasswordSecure([string]$Text) { ConvertTo-LabSecureString -Text $Text }
}

Describe 'Read-LabConfig' {
    It 'accepts the lab.json the lab ships with' {
        $script:config.forest.name | Should -Be 'lab.test'
        @($script:config.gpos).Count | Should -Be 4
        Get-ConfigOutcome { } | Should -Be 'accepted'
    }
    It 'refuses <what>, and accepts the file once that change is undone' -ForEach @(
        @{ what = 'a forest name that is not a .test name'; change = { param($c) $c.forest.name = 'lab.example.com' }; expect = '*must be a lower case name ending in .test*' }
        @{ what = 'a computer name longer than 15 characters'; change = { param($c) $c.computerName = 'THISNAMEISFAR-TOOLONG' }; expect = '*not a valid NetBIOS computer name*' }
        @{ what = 'a NetBIOS domain name equal to the computer name'; change = { param($c) $c.forest.netbios = 'LABDC01' }; expect = '*must differ*' }
        @{ what = 'a gateway outside the guest subnet'; change = { param($c) $c.network.gateway = '192.168.7.1' }; expect = '*gateway is not in the guest subnet*' }
        @{ what = 'a CNAME that points outside the zone'; change = { param($c) $c.dns.records[3].target = 'files01.other.test.' }; expect = '*outside the zone*' }
        @{ what = 'a CNAME that points at a name with no A record'; change = { param($c) $c.dns.records[3].target = 'nothere.lab.test.' }; expect = '*has no A record*' }
        @{ what = 'a CNAME target without the closing dot'; change = { param($c) $c.dns.records[3].target = 'files01.lab.test' }; expect = '*ending in a dot*' }
        @{ what = 'an A record listed twice'; change = { param($c) $c.dns.records[1].name = 'app01' }; expect = '*listed twice*' }
        @{ what = 'a PTR address outside its reverse zone'; change = { param($c) $c.dns.reverseZones[0].ptr[1].address = '10.9.9.9' }; expect = '*outside the reverse zone*' }
        @{ what = 'a DHCP range outside its scope network'; change = { param($c) $c.dhcp.scope.endRange = '10.20.31.200' }; expect = '*range is outside the scope network*' }
        @{ what = 'a DHCP range that starts after it ends'; change = { param($c) $c.dhcp.scope.startRange = '10.20.30.201' }; expect = '*starts at or after its end*' }
        @{ what = 'an exclusion outside the range'; change = { param($c) $c.dhcp.exclusions[0].end = '10.20.30.250' }; expect = '*not inside the DHCP range*' }
        @{ what = 'a reservation inside an exclusion'; change = { param($c) $c.dhcp.reservations[0].ipAddress = '10.20.30.155' }; expect = '*inside an exclusion*' }
        @{ what = 'a reservation outside the scope'; change = { param($c) $c.dhcp.reservations[0].ipAddress = '10.20.99.10' }; expect = '*outside the scope network*' }
        @{ what = 'a reservation whose client id is not a MAC address'; change = { param($c) $c.dhcp.reservations[0].clientId = '0015.5D00.0001' }; expect = '*not a MAC address*' }
        @{ what = 'an OU listed before its parent'; change = { param($c) $c.ous = @($c.ous[1], $c.ous[0]) + @($c.ous[2..4]) }; expect = '*listed before its parent*' }
        @{ what = 'a GPO linked to an OU that does not exist'; change = { param($c) $c.gpos[2].links = @('LabCorp/Nowhere') }; expect = '*not in the OU tree*' }
        @{ what = 'a GPO that sets nothing'; change = { param($c) $c.gpos[0].registry = @() }; expect = '*sets nothing*' }
        @{ what = 'a GPO value of an unsupported type'; change = { param($c) $c.gpos[0].registry[0].type = 'Binary' }; expect = '*unsupported type*' }
        @{ what = 'a GPO key outside HKLM and HKCU'; change = { param($c) $c.gpos[0].registry[0].key = 'HKCR\Software\x' }; expect = '*must start with HKLM*' }
        @{ what = 'a group in an OU that is not in the tree'; change = { param($c) $c.groups[0].ou = 'LabCorp/Ghosts' }; expect = '*not in the OU tree*' }
        @{ what = 'a lockout observation window longer than the lockout duration'; change = { param($c) $c.passwordPolicy.lockoutObservationMinutes = 90 }; expect = '*observation window cannot be longer*' }
    ) {
        Get-ConfigOutcome $change | Should -BeLike $expect
        Get-ConfigOutcome { } | Should -Be 'accepted'
    }
    It 'says so when the file does not exist' {
        { Read-LabConfig -Path (Join-Path ([System.IO.Path]::GetTempPath()) 'no-such-lab.json') } | Should -Throw '*does not exist*'
    }
}

Describe 'the address helpers' {
    It 'turns <address> into <number>' -ForEach @(
        @{ address = '0.0.0.0'; number = 0 }
        @{ address = '10.0.2.15'; number = 167772687 }
        @{ address = '255.255.255.255'; number = 4294967295 }
    ) { (ConvertTo-LabIpNumber -Address $address) | Should -Be $number }
    It 'refuses <bad>' -ForEach @(@{ bad = '10.0.2' }, @{ bad = '10.0.2.256' }, @{ bad = '10.0.2.x' }, @{ bad = '' }, @{ bad = '1.2.3.4.5' }) {
        { ConvertTo-LabIpNumber -Address $bad } | Should -Throw '*is not an IPv4 address*'
    }
    It 'agrees with an independent calculation on 300 seeded random address and subnet pairs' {
        $random = [System.Random]::new(20261129)
        $disagreements = 0
        foreach ($i in 1..300) {
            $prefix = $random.Next(8, 31)
            $net = ('{0}.{1}.{2}.{3}' -f $random.Next(0, 256), $random.Next(0, 256), $random.Next(0, 256), $random.Next(0, 256))
            # Half the probes are drawn from inside the subnet, half from anywhere.
            $netBytes = [System.Net.IPAddress]::Parse($net).GetAddressBytes(); [array]::Reverse($netBytes)
            $netValue = [System.BitConverter]::ToUInt32($netBytes, 0)
            $mask = [uint32](([uint64]4294967295 -shl (32 - $prefix)) -band 4294967295)
            $probeValue = if ($i % 2 -eq 0) { [uint32](($netValue -band $mask) -bor ([uint32]$random.Next(0, 65536) -band (-bnot $mask))) } else { [uint32]($random.NextInt64(0, 4294967296)) }
            $probeBytes = [System.BitConverter]::GetBytes($probeValue); [array]::Reverse($probeBytes)
            $probe = ([System.Net.IPAddress]::new($probeBytes)).ToString()
            $expected = (($probeValue -band $mask) -eq ($netValue -band $mask))
            if ((Test-LabIpInSubnet -Address $probe -Network $net -PrefixLength $prefix) -ne $expected) { $disagreements++ }
        }
        $disagreements | Should -Be 0
    }
    It 'names the reverse zone of <network>' -ForEach @(
        @{ network = '10.0.2.0/24'; zone = '2.0.10.in-addr.arpa' }
        @{ network = '192.168.0.0/16'; zone = '168.192.in-addr.arpa' }
        @{ network = '10.0.0.0/8'; zone = '10.in-addr.arpa' }
    ) { Get-LabReverseZoneName -Network $network | Should -Be $zone }
    It 'refuses a reverse zone that is not a /8, /16 or /24' { { Get-LabReverseZoneName -Network '10.0.2.0/25' } | Should -Throw '*must be a /8, /16 or /24*' }
}

Describe 'the seed users file' {
    It 'is read as ten users and its SHA-256 is pinned, so an edit to the seed is a deliberate change' {
        @(Read-LabUserCsv -Path $script:csvPath -Config $script:config).Count | Should -Be 10
        Get-LabFileHash -Path $script:csvPath | Should -Be 'eb6b455924aa42c9327c18ff0304ecccf89848f4e663113156429a5d1f04cca7'
    }
    It 'hashes the same text the same way whatever the line endings' {
        $lf = Join-Path ([System.IO.Path]::GetTempPath()) ('h-{0}-lf.txt' -f [guid]::NewGuid().ToString('N'))
        $crlf = Join-Path ([System.IO.Path]::GetTempPath()) ('h-{0}-crlf.txt' -f [guid]::NewGuid().ToString('N'))
        try {
            [System.IO.File]::WriteAllText($lf, "a,b`nc,d`n")
            [System.IO.File]::WriteAllText($crlf, "a,b`r`nc,d`r`n")
            Get-LabFileHash -Path $lf | Should -Be (Get-LabFileHash -Path $crlf)
            [System.IO.File]::WriteAllText($crlf, "a,b`r`nc,e`r`n")
            Get-LabFileHash -Path $lf | Should -Not -Be (Get-LabFileHash -Path $crlf)
        }
        finally { Remove-Item -LiteralPath $lf, $crlf -Force -ErrorAction SilentlyContinue }
    }
    It 'splits the groups, builds the display name and keeps the OU path' {
        $u = @(Read-LabUserCsv -Path $script:csvPath -Config $script:config) | Where-Object SamAccountName -EQ 'dlim'
        $u.DisplayName | Should -Be 'Dante Lim'
        $u.Groups | Should -Be @('GG-Finance', 'DL-Share-Finance-RW')
        $u.Ou | Should -Be 'LabCorp/Users'
        (@(Read-LabUserCsv -Path $script:csvPath -Config $script:config) | Where-Object SamAccountName -EQ 'jdelrosario').Groups.Count | Should -Be 0
    }
    It 'refuses <what>, and the good row beside it reads fine' -ForEach @(
        @{ what = 'an account name with a capital letter'; row = 'Bad,A,B,T,D,LabCorp/Users,'; expect = '*is not a valid account name*' }
        @{ what = 'an account name that is too long'; row = 'abcdefghijklmnopqrstuvwxyz,A,B,T,D,LabCorp/Users,'; expect = '*is not a valid account name*' }
        @{ what = 'an OU that is not in the tree'; row = 'bad,A,B,T,D,LabCorp/Nowhere,'; expect = '*not in the OU tree*' }
        @{ what = 'a group lab.json does not declare'; row = 'bad,A,B,T,D,LabCorp/Users,GG-Nope'; expect = '*does not declare*' }
        @{ what = 'a missing surname'; row = 'bad,A,,T,D,LabCorp/Users,'; expect = '*needs a given name and a surname*' }
    ) {
        $header = 'SamAccountName,GivenName,Surname,Title,Department,Ou,Groups'
        Get-CsvOutcome "$header`n$row" | Should -BeLike $expect
        Get-CsvOutcome "$header`nfine,A,B,T,D,LabCorp/Users,GG-IT" | Should -Be 1
    }
    It 'refuses an account name that appears twice' {
        $header = 'SamAccountName,GivenName,Surname,Title,Department,Ou,Groups'
        Get-CsvOutcome "$header`nsame,A,B,T,D,LabCorp/Users,`nsame,C,D,T,D,LabCorp/Users," | Should -BeLike '*appears twice*'
    }
}

Describe 'Compare-LabUserState and Get-LabUserReport' {
    BeforeAll {
        $script:expected = @(Read-LabUserCsv -Path $script:csvPath -Config $script:config)
        function Get-Actual { @($script:expected | ForEach-Object { [pscustomobject]@{ SamAccountName = $_.SamAccountName; Ou = $_.Ou; Enabled = ($_.Ou -notlike '*/Disabled'); Title = $_.Title; Department = $_.Department; Groups = @($_.Groups); Tag = 'lab-seed' } }) }
        function Get-Status($Actual, $Name) { (@(Compare-LabUserState -Expected $script:expected -Actual $Actual -Tag 'lab-seed') | Where-Object SamAccountName -EQ $Name).Status }
    }
    It 'reports every user Verified and the run Complete when AD matches the CSV' {
        $rows = @(Compare-LabUserState -Expected $script:expected -Actual (Get-Actual) -Tag 'lab-seed')
        @($rows | Where-Object Status -EQ 'Verified').Count | Should -Be 10
        $report = Get-LabUserReport -Comparison $rows
        $report.Outcome | Should -Be 'Complete'
        $report.Verified | Should -Be 10
    }
    It 'names a missing account, and the run is Incomplete' {
        $actual = @(Get-Actual | Where-Object SamAccountName -NE 'gtan')
        Get-Status $actual 'gtan' | Should -Be 'Missing'
        (Get-LabUserReport -Comparison @(Compare-LabUserState -Expected $script:expected -Actual $actual -Tag 'lab-seed')).Outcome | Should -Be 'Incomplete'
    }
    It 'names each kind of mismatch: <what>' -ForEach @(
        @{ what = 'OU'; change = { param($a) $a.Ou = 'LabCorp/Disabled'; $a.Enabled = $false }; like = '*OU is LabCorp/Disabled*' }
        @{ what = 'enabled flag'; change = { param($a) $a.Enabled = $false }; like = '*Enabled is False*' }
        @{ what = 'title'; change = { param($a) $a.Title = 'Intern' }; like = "*Title is 'Intern'*" }
        @{ what = 'department'; change = { param($a) $a.Department = 'Sales' }; like = "*Department is 'Sales'*" }
        @{ what = 'a missing group'; change = { param($a) $a.Groups = @() }; like = '*groups are ''''*' }
    ) {
        $actual = Get-Actual
        & $change ($actual | Where-Object SamAccountName -EQ 'amendoza')
        $row = @(Compare-LabUserState -Expected $script:expected -Actual $actual -Tag 'lab-seed') | Where-Object SamAccountName -EQ 'amendoza'
        $row.Status | Should -Be 'Mismatch'
        ($row.Differences -join ' ') | Should -BeLike $like
    }
    It 'treats the disabled contractor as correct only while disabled' {
        $actual = Get-Actual
        ($actual | Where-Object SamAccountName -EQ 'jdelrosario').Enabled | Should -BeFalse
        Get-Status $actual 'jdelrosario' | Should -Be 'Verified'
        ($actual | Where-Object SamAccountName -EQ 'jdelrosario').Enabled = $true
        Get-Status $actual 'jdelrosario' | Should -Be 'Mismatch'
    }
    It 'reports an extra account only when it carries the seed tag' {
        $stray = [pscustomobject]@{ SamAccountName = 'stray'; Ou = 'LabCorp/Users'; Enabled = $true; Title = ''; Department = ''; Groups = @(); Tag = 'lab-seed' }
        $other = [pscustomobject]@{ SamAccountName = 'handmade'; Ou = 'LabCorp/Users'; Enabled = $true; Title = ''; Department = ''; Groups = @(); Tag = '' }
        $rows = @(Compare-LabUserState -Expected $script:expected -Actual (@(Get-Actual) + @($stray, $other)) -Tag 'lab-seed')
        ($rows | Where-Object Status -EQ 'Extra').SamAccountName | Should -Be 'stray'
        @($rows | Where-Object SamAccountName -EQ 'handmade').Count | Should -Be 0
        (Get-LabUserReport -Comparison $rows).Extra | Should -Be 1
        (Get-LabUserReport -Comparison $rows).Outcome | Should -Be 'Incomplete'
    }
    It 'counts only what the comparison holds: an empty comparison has nothing verified' {
        $r = Get-LabUserReport -Comparison @()
        $r.Verified | Should -Be 0
        $r.Outcome | Should -Be 'Complete'
    }
}

Describe 'Get-LabAnswerFileText' {
    It 'is well formed XML that names the computer, the image and the three setup passes' {
        $xml = [xml](Get-LabAnswerFileText -ComputerName $script:labName -AdminPassword (Get-PasswordSecure 'Lab-pass-Word-12345!') -ImageIndex 4)
        $ns = [System.Xml.XmlNamespaceManager]::new($xml.NameTable); $ns.AddNamespace('u', 'urn:schemas-microsoft-com:unattend')
        @($xml.SelectNodes('//u:settings', $ns) | ForEach-Object pass) | Should -Be @('windowsPE', 'specialize', 'oobeSystem')
        $xml.SelectSingleNode('//u:ComputerName', $ns).InnerText | Should -Be 'LABDC01'
        $xml.SelectSingleNode('//u:MetaData/u:Value', $ns).InnerText | Should -Be '4'
        $xml.SelectSingleNode('//u:DiskConfiguration//u:WillWipeDisk', $ns).InnerText | Should -Be 'true'
        $xml.SelectSingleNode('//u:FirstLogonCommands//u:CommandLine', $ns).InnerText | Should -BeLike '*Bootstrap.ps1*'
    }
    It 'carries a password with XML special characters back unchanged' {
        $password = 'a&b<c>"d''e-12345'
        $xml = [xml](Get-LabAnswerFileText -ComputerName $script:labName -AdminPassword (Get-PasswordSecure $password))
        $ns = [System.Xml.XmlNamespaceManager]::new($xml.NameTable); $ns.AddNamespace('u', 'urn:schemas-microsoft-com:unattend')
        $xml.SelectSingleNode('//u:AdministratorPassword/u:Value', $ns).InnerText | Should -Be $password
        $xml.SelectSingleNode('//u:AutoLogon/u:Password/u:Value', $ns).InnerText | Should -Be $password
    }
    It 'refuses a computer name Windows would not accept, and the image index outside 1 to 8' {
        { Get-LabAnswerFileText -ComputerName $script:badName -AdminPassword (Get-PasswordSecure 'xxxxxxxxxxxx') } | Should -Throw
        { Get-LabAnswerFileText -ComputerName $script:longName -AdminPassword (Get-PasswordSecure 'xxxxxxxxxxxx') } | Should -Throw
        { Get-LabAnswerFileText -ComputerName $script:okName -AdminPassword (Get-PasswordSecure 'xxxxxxxxxxxx') -ImageIndex 9 } | Should -Throw
        { Get-LabAnswerFileText -ComputerName $script:okName -AdminPassword (Get-PasswordSecure 'xxxxxxxxxxxx') } | Should -Not -Throw
    }
}

Describe 'Read-LabSecret' {
    It 'reads a NAME=value line and a bare password, and refuses a short one or a missing file' {
        $file = Join-Path ([System.IO.Path]::GetTempPath()) ('s-{0}.txt' -f [guid]::NewGuid().ToString('N'))
        try {
            Set-Content -LiteralPath $file -Value 'ADMIN_PASSWORD=twelve-chars-ok'
            [System.Net.NetworkCredential]::new('', (Read-LabSecret -Path $file)).Password | Should -Be 'twelve-chars-ok'
            Set-Content -LiteralPath $file -Value 'a-bare-password-123'
            [System.Net.NetworkCredential]::new('', (Read-LabSecret -Path $file)).Password | Should -Be 'a-bare-password-123'
            Set-Content -LiteralPath $file -Value 'short'
            { Read-LabSecret -Path $file } | Should -Throw '*at least 12 characters*'
        }
        finally { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
        { Read-LabSecret -Path $file } | Should -Throw '*does not exist*'
    }
}

Describe 'Get-LabQemuArgument' {
    BeforeAll {
        function Get-ArgumentList([hashtable]$Extra = @{}) { $a = @{ QemuPath = 'q'; DiskPath = 'd.qcow2' }; foreach ($k in $Extra.Keys) { $a[$k] = $Extra[$k] }; Get-LabQemuArgument @a }
    }
    It 'asks for the Windows Hypervisor Platform with its own interrupt controller, and software emulation when told to' {
        (Get-ArgumentList) | Should -Contain 'whpx,kernel-irqchip=on'
        (Get-ArgumentList @{ Accelerator = 'tcg' }) | Should -Contain 'tcg,thread=multi'
    }
    It 'lets QEMU exit when Windows restarts, so the lab starts a fresh process instead of resetting one' {
        (Get-ArgumentList) | Should -Contain '-no-reboot'
    }
    It 'gives the guest the host UTC time as its real time clock, matching the UTC time zone of the answer file' {
        $a = Get-ArgumentList
        $a[($a.IndexOf('-rtc') + 1)] | Should -Be 'base=utc,clock=host'
    }
    It 'forwards only the WinRM and RDP ports, bound to 127.0.0.1' {
        $net = (Get-ArgumentList) | Where-Object { $_ -like 'user,*' }
        $net | Should -Be 'user,id=net0,hostfwd=tcp:127.0.0.1:15986-:5986,hostfwd=tcp:127.0.0.1:13389-:3389'
        (Get-ArgumentList @{ WinRmPort = 25986; RdpPort = 23389 }) | Where-Object { $_ -like 'user,*' } | Should -Be 'user,id=net0,hostfwd=tcp:127.0.0.1:25986-:5986,hostfwd=tcp:127.0.0.1:23389-:3389'
    }
    It 'attaches the install disc and the answer disc only when given them, and boots the disk first' {
        $with = Get-ArgumentList @{ IsoPath = 'w.iso'; AnswerIsoPath = 'a.iso' }
        ($with | Where-Object { $_ -like 'file=w.iso*' }) | Should -Not -BeNullOrEmpty
        ($with | Where-Object { $_ -like 'file=a.iso*' }) | Should -Not -BeNullOrEmpty
        ((Get-ArgumentList) | Where-Object { $_ -like '*cdrom*' }) | Should -BeNullOrEmpty
        ($with | Where-Object { $_ -like 'ide-hd*' }) | Should -BeLike '*bootindex=1'
    }
    It 'uses the sizes it is given and keeps the monitor on the loopback address' {
        $a = Get-ArgumentList @{ MemoryMb = 8192; Cpus = 6 }
        $a[($a.IndexOf('-m') + 1)] | Should -Be '8192'
        $a[($a.IndexOf('-smp') + 1)] | Should -Be '6'
        ($a | Where-Object { $_ -like 'tcp:*' }) | Should -Be 'tcp:127.0.0.1:14444,server=on,wait=off'
    }
}

Describe 'Get-LabGuestEndpoint' {
    It 'signs in as the local administrator before the promotion and as the domain administrator after it' {
        (Get-LabGuestEndpoint -Config $script:config).UserName | Should -Be 'Administrator'
        (Get-LabGuestEndpoint -Config $script:config -DomainJoined).UserName | Should -Be 'Administrator@lab.test'
        (Get-LabGuestEndpoint -Config $script:config -WinRmPort 25986).Port | Should -Be 25986
        (Get-LabGuestEndpoint -Config $script:config).ComputerName | Should -Be '127.0.0.1'
    }
}

Describe 'ConvertTo-LabVmStatus' {
    It 'reads the monitor answer <what> as <status>' -ForEach @(
        @{ what = 'running with cursor-control bytes around it'; text = "i`e[K`e[Din`e[K`nVM status: running`n(qemu) "; status = 'running' }
        @{ what = 'paused'; text = "info status`nVM status: paused`n(qemu) "; status = 'paused' }
        @{ what = 'paused for a reason'; text = "VM status: paused (internal-error)"; status = 'paused' }
        @{ what = 'empty'; text = ''; status = 'unreachable' }
        @{ what = 'something else'; text = "unknown command: 'info stat'"; status = 'unreachable' }
    ) { ConvertTo-LabVmStatus -Text $text | Should -Be $status }
}

Describe 'what the executor phase relies on' {
    It 'finds Spooler on the remediation allowlist, the service the lab restarts' {
        $rules = Get-Content -LiteralPath (Join-Path $PSScriptRoot '../MspAutomation/data/remediation_rules.json') -Raw | ConvertFrom-Json
        @($rules.rules | Where-Object action -EQ 'restart-service' | ForEach-Object { $_.serviceAllowlist }) | Should -Contain 'Spooler'
        @($rules.rules | Where-Object action -EQ 'restart-service' | ForEach-Object { $_.serviceAllowlist }) | Should -Not -Contain 'Dhcp'
    }
}
