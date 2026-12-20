# ==============================================================================
# vCenter 인벤토리에서 샌드픽 VM 이름 바꾸기 (VMware PowerCLI)
#
#   .\rename-vm.ps1 -VCenter vcsa.rangers.lab -OldName ubuntu-2404-tpl-01 -NewName kr-sendpic
#
# - VM 안의 호스트 이름은 setup-vm.sh 가 바꿔요. 이 스크립트는 vCenter 에 보이는 이름만 바꿔요.
# - 데이터스토어의 폴더·VMDK 파일 이름은 그대로예요. 맞추려면 이름을 바꾼 뒤 다른 데이터스토어로
#   Storage vMotion 하면 새 이름으로 바뀌어요.
# - PowerCLI 가 없으면: Install-Module VMware.PowerCLI -Scope CurrentUser
# ==============================================================================
param(
  [Parameter(Mandatory = $true)][string]$VCenter,
  [Parameter(Mandatory = $true)][string]$OldName,
  [string]$NewName = "kr-sendpic",
  [string]$Notes = "SendPic (s.withpic.app) - Ubuntu 24.04, lcscom/sendpic"
)
$ErrorActionPreference = "Stop"

if (-not (Get-Module -ListAvailable -Name VMware.VimAutomation.Core)) {
  throw "PowerCLI 가 없어요. 먼저 실행: Install-Module VMware.PowerCLI -Scope CurrentUser"
}
Import-Module VMware.VimAutomation.Core | Out-Null
Set-PowerCLIConfiguration -Scope Session -InvalidCertificateAction Ignore -ParticipateInCeip $false -Confirm:$false | Out-Null

$cred = Get-Credential -Message "$VCenter 계정"
Connect-VIServer -Server $VCenter -Credential $cred | Out-Null
try {
  if (Get-VM -Name $NewName -ErrorAction SilentlyContinue) { throw "'$NewName' 이름의 VM 이 이미 있어요." }
  $vm = Get-VM -Name $OldName
  if (@($vm).Count -ne 1) { throw "'$OldName' 과 일치하는 VM 이 $(@($vm).Count) 개예요. 정확한 이름을 넣으세요." }
  $vm = Set-VM -VM $vm -Name $NewName -Notes $Notes -Confirm:$false
  Write-Host "VM 이름 변경: $OldName -> $($vm.Name)" -ForegroundColor Green
  Write-Host "전원: $($vm.PowerState), vCPU $($vm.NumCpu), 메모리 $($vm.MemoryGB)GB, 게스트 IP $($vm.Guest.IPAddress -join ', ')"
} finally {
  Disconnect-VIServer -Server $VCenter -Confirm:$false | Out-Null
}
