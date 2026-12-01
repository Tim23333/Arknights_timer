const labels = {
  installed: '已安装', missing: '未检测到 Npcap', disabled: '已安装，驱动服务已禁用',
  restart: '安装完成，需重启 Windows', cancelled: '已取消安装', unsupported: 'Npcap 仅支持 Windows',
};

export function bindDependencySettings(doc, desktop) {
  const detect = doc.getElementById('npcap-detect');
  const install = doc.getElementById('npcap-install');
  const status = doc.getElementById('npcap-status');
  let busy = false;
  let supported = Boolean(desktop?.dataTools);
  if (!supported) {
    detect.disabled = install.disabled = true;
    status.textContent = '请在 Windows 桌面端管理 Npcap。';
  }
  async function run(action) {
    if (busy || !supported) return;
    busy = detect.disabled = install.disabled = true;
    status.textContent = action === 'npcap-detect' ? '正在检测…' : '正在打开安装程序，完成后将重新检测…';
    try {
      const result = await desktop.dataTools(action);
      if (!Object.hasOwn(labels, result)) throw new Error('无法确认 Npcap 状态，请重新检测。');
      status.textContent = labels[result];
      supported = result !== 'unsupported';
      if (result !== 'cancelled') install.textContent = ['installed','disabled'].includes(result) ? '重新安装 Npcap' : '安装 Npcap';
    } catch (error) {
      status.textContent = String(error.message || error).replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '');
    } finally {
      busy = false;
      detect.disabled = install.disabled = !supported;
    }
  }
  detect.onclick = () => run('npcap-detect');
  install.onclick = () => run('npcap-install');
  return () => run('npcap-detect');
}
