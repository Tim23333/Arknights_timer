import {metrics, roundLabel, seats} from './fields.mjs';
import {bossSummary, display, hasBossResult, overviewRows, reportBossRounds} from './report.mjs';

export function download(doc, blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = doc.createElement('a');
  link.href = url;
  link.download = filename;
  try { link.click(); }
  finally { setTimeout(() => URL.revokeObjectURL(url), 1000); }
}

export function reportImage(doc, report, onFallback) {
  const rows = overviewRows(report, onFallback).slice(0,100);
  const art = doc.createElement('canvas');
  art.width = 1520;
  const boss = reportBossRounds(report).filter(round => hasBossResult(report?.rounds?.[round]));
  art.height = 102 + rows.length * 35 + (boss.length ? 200 : 0);
  const ctx = art.getContext('2d');
  ctx.fillStyle = '#f5f8fa';
  ctx.fillRect(0,0,art.width,art.height);
  ctx.fillStyle = '#17313e';
  ctx.font = 'bold 24px sans-serif';
  ctx.fillText('卫戍战报 · 微风的工具包',24,36);
  const keys = ['round','phase',...metrics.flatMap(([key]) => seats.map(seat => key + seat))];
  const labels = ['回合','阶段',...metrics.flatMap(([, label]) => seats.map(seat => label + ' ' + seat))];
  const widths = [108,105,...Array(16).fill(79)];
  const line = (values, y, header = false) => {
    ctx.font = (header ? 'bold ' : '') + '13px sans-serif';
    values.reduce((x,value,index) => {
      ctx.fillText(display(value),x,y,widths[index]-8);
      return x + widths[index];
    },24);
  };
  line(labels,69,true);
  rows.forEach((row,index) => {
    const y = 91 + index * 35;
    ctx.fillStyle = index % 2 ? '#edf3f6' : '#ffffff';
    ctx.fillRect(16,y-15,1484,34);
    ctx.fillStyle = '#17313e';
    line(keys.map(key => key === 'round' && Number.isInteger(row.round) ? roundLabel(row.round) : row[key]),y+6,row.id === 'total');
  });
  if (boss.length) {
    let y = 112 + rows.length * 35;
    ctx.font = 'bold 18px sans-serif';
    ctx.fillText('Boss 贡献与伤害',24,y);
    y += 28;
    ctx.font = '14px sans-serif';
    for (const player of bossSummary(report,boss[0],boss)) {
      ctx.fillText([player.player, ...boss.map(round => roundLabel(round) + ' ' + player['round' + round])].join('　　'),24,y);
      y += 29;
    }
  }
  return new Promise((resolve, reject) => art.toBlob(blob => {
    if (blob) resolve(blob);
    else reject(new Error('战报图片生成失败'));
  }, 'image/png'));
}
