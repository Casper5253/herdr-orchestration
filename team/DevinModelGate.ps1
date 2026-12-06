# The one live price gate for a Devin launch, shared by both team launchers.
# Being on policy.devin.allowed_models is not enough: `devin models list` must
# offer the model and tag it Free right now, or the launch is refused.
function Get-DevinUsability {
    param($Policy, $Now = $null)
    if ($null -eq $Now) { $Now = [DateTimeOffset]::UtcNow }
    $Now = [DateTimeOffset]$Now
    if (-not $Policy.devin.enabled) {
        return [pscustomobject]@{
            Usable = $false; Kind = 'disabled'; EndsAt = $null
            Reason = 'policy.devin.enabled is false'
        }
    }
    $raw = [string]$Policy.devin.promo.ends_at
    $zoned = $raw -match '^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}(?::?\d{2})?)$'
    $endsAt = $null
    if ($zoned) {
        try { $endsAt = [DateTimeOffset]::Parse($raw, [System.Globalization.CultureInfo]::InvariantCulture) } catch {}
    }
    if (-not $endsAt) {
        return [pscustomobject]@{
            Usable = $false; Kind = 'invalid'; EndsAt = $null
            Reason = 'no valid policy.devin.promo.ends_at'
        }
    }
    if ($Now -ge $endsAt) {
        return [pscustomobject]@{
            Usable = $false; Kind = 'expired'; EndsAt = $endsAt
            Reason = 'SWE-2.1 promotion ended; re-verify pricing and get the user''s approval before re-enabling'
        }
    }
    return [pscustomobject]@{
        Usable = $true; Kind = 'usable'; EndsAt = $endsAt
        Reason = 'promotion active'
    }
}

function Assert-DevinModelFree {
    param($Policy, [string]$Model)
    if ($Model -cnotin $Policy.devin.allowed_models) {
        throw 'Devin model is not in policy.devin.allowed_models; refusing a paid or retired model.'
    }
    $modelOut = devin models list --format json | Out-String
    if ($LASTEXITCODE -ne 0) { throw 'devin models list failed.' }
    $catalog = try { $modelOut | ConvertFrom-Json } catch { throw 'devin models list returned no JSON.' }
    $variants = @($catalog.families | ForEach-Object { $_.variants } | Where-Object { $_.model_uid -ceq $Model })
    if ($variants.Count -ne 1 -or $variants[0].cost_tier -cne 'Free') {
        throw 'Devin model is unavailable or not Free; refusing launch.'
    }
}
