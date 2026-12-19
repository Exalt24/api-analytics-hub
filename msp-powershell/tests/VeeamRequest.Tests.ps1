#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# The one HTTP call the Veeam functions make: a bearer GET with the x-api-version header, to a path under /api/v1 only. Invoke-WebRequest is replaced; no server was reached.
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingConvertToSecureStringWithPlainText', '', Justification = 'A placeholder token for a mocked request.')]
param()

BeforeAll {
    Import-Module (Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1') -Force
}

Describe 'Invoke-MspVeeamRequest' {
    It 'sends a bearer GET with the x-api-version header to the path and query it was given' {
        InModuleScope MspAutomation {
            Mock Invoke-WebRequest { [pscustomobject]@{ StatusCode = 200; Content = '{"data":[]}' } }
            $s = [pscustomobject]@{ BaseUrl = 'https://vbr.acme.example:9419/'; Token = (ConvertTo-SecureString 'placeholder-token' -AsPlainText -Force) }
            $r = Invoke-MspVeeamRequest -Session $s -Path '/api/v1/restorePoints' -QueryString 'skip=0&limit=200'
            $r.StatusCode | Should -Be 200
            Should -Invoke Invoke-WebRequest -Times 1 -Exactly -ParameterFilter { $Uri -eq 'https://vbr.acme.example:9419/api/v1/restorePoints?skip=0&limit=200' -and $Method -eq 'GET' -and $Headers['x-api-version'] -eq '1.3-rev3' -and $Authentication -eq 'Bearer' }
        }
    }
    It 'refuses a path outside /api/v1 and a path that climbs out of it' {
        InModuleScope MspAutomation {
            Mock Invoke-WebRequest { [pscustomobject]@{ StatusCode = 200; Content = '{}' } }
            $s = [pscustomobject]@{ BaseUrl = 'https://vbr.acme.example:9419'; Token = (ConvertTo-SecureString 'placeholder-token' -AsPlainText -Force) }
            { Invoke-MspVeeamRequest -Session $s -Path '/api/v1/../admin' } | Should -Throw
            { Invoke-MspVeeamRequest -Session $s -Path '/other/path' } | Should -Throw
            Should -Invoke Invoke-WebRequest -Times 0 -Exactly
        }
    }
}
