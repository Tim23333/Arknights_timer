const {lstat, readdir, realpath, unlink} = require('node:fs/promises');
const path = require('node:path');

const localeGroups = [
  {directory:'locales', extension:'.pak', required:'zh-CN.pak', keep:name => name === 'zh-CN.pak'},
  {directory:'resources/backend/_internal/PySide6/translations', extension:'.qm',
    required:'qtbase_zh_CN.qm', keep:name => name.endsWith('_zh_CN.qm')},
];

async function checkPackagedLocales(output, {prune = false} = {}) {
  const root = await realpath(output);
  const extras = [];
  for (const {directory, extension, required, keep} of localeGroups) {
    const folder = path.join(root, directory);
    if (path.relative(folder, await realpath(folder)) !== '') throw new Error('语言包目录被重定向：' + directory);
    const entries = await readdir(folder, {withFileTypes:true});
    if (!entries.some(entry => entry.name === required)) throw new Error('缺少简体中文语言包：' + required);
    for (const entry of entries) {
      if (!entry.name.toLowerCase().endsWith(extension)) continue;
      if (!entry.isFile()) throw new Error('语言包必须是普通文件：' + entry.name);
      const file = path.join(folder, entry.name);
      if (keep(entry.name)) {
        if (!(await lstat(file)).size) throw new Error('简体中文语言包无效：' + entry.name);
        continue;
      }
      if (!prune) throw new Error('发行包包含多余语言包：' + entry.name);
      extras.push(file);
    }
  }
  for (const file of extras) await unlink(file);
}

module.exports = {checkPackagedLocales};
