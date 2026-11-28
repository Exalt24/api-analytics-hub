@{
    RootModule            = 'MspAutomation.psm1'
    ModuleVersion         = '0.1.0'
    GUID                  = 'b6a9a0c4-5d0e-4f0e-9d49-7c0f5a1d2e31'
    Author                = 'Daniel Alexis Cruz'
    Description           = 'MSP automation helpers: NinjaOne and ConnectWise Manage REST calls, an alert remediation runbook with verification, and ticket auto-triage. Written from the vendors public documentation and tested against stand-in servers, never a live tenant.'
    PowerShellVersion     = '7.0'
    CompatiblePSEditions  = @('Core')
    FunctionsToExport     = @(
        'Connect-NinjaOne'
        'Get-NinjaAlert'
        'Connect-ConnectWise'
        'Get-ConnectWiseTicket'
        'New-ConnectWiseTicket'
        'Update-ConnectWiseTicket'
        'Add-ConnectWiseTicketNote'
        'Resolve-MspRemediationAction'
        'Invoke-MspAlertRemediation'
        'Invoke-MspWindowsAction'
        'Invoke-MspTicketTriage'
    )
    CmdletsToExport       = @()
    VariablesToExport     = @()
    AliasesToExport       = @()
    PrivateData           = @{ PSData = @{ Tags = @('MSP', 'NinjaOne', 'ConnectWise', 'automation'); LicenseUri = 'https://github.com/Exalt24/api-analytics-hub/blob/main/LICENSE' } }
}
