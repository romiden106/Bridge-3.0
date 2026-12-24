# Run as administrator. No router forwarding or public internet rule.
$ErrorActionPreference = 'Stop'
$port=8765
$udp=8766
Get-NetFirewallRule -DisplayName 'GlassBridge V4 *' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName 'GlassBridge V4 Local TCP' -Direction Inbound -Action Allow -Protocol TCP -LocalPort $port -RemoteAddress LocalSubnet -Profile Any | Out-Null
New-NetFirewallRule -DisplayName 'GlassBridge V4 Local Discovery' -Direction Inbound -Action Allow -Protocol UDP -LocalPort $udp -RemoteAddress LocalSubnet -Profile Any | Out-Null
Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {$_.Name -like '*Tailscale*' -or $_.InterfaceDescription -like '*Tailscale*'} | ForEach-Object {
  New-NetFirewallRule -DisplayName "GlassBridge V4 Tailscale TCP $($_.ifIndex)" -Direction Inbound -Action Allow -Protocol TCP -LocalPort $port -RemoteAddress '100.64.0.0/10' -InterfaceAlias $_.Name -Profile Any | Out-Null
}
Write-Host 'GlassBridge firewall configured for local networks and installed Tailscale adapter.'
