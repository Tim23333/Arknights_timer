// Timeline press-bubble phrases adapted from dsh-whale-widget 0.4.2, MIT, Copyright (c) 2026 MeteorNOX.
const phrases = [
  {"t": "好医生...↓", "w": 10, "bold": true, "size": 22},
  {"t": "好女孩...↓", "w": 10, "bold": true, "size": 22},
  {"t": "325...", "w": 10, "bold": true, "size": 22},
  {"t": "799...", "w": 1, "bold": true, "size": 22, "rgb": "candy", "color": ""},
  {"t": "难道说...", "w": 3, "bold": true, "size": 11},
  {"t": "没吃饱喵", "w": 3, "bold": true, "size": 10},
  {"t": "终于上当了！", "w": 3, "bold": true},
  {"t": "不知道用户有什么用，先养着吧～", "w": 3, "bold": true, "size": 11},
  {"t": "我...我...我也要读内存吗?", "w": 3, "bold": true},
  {"t": "你的模拟器爆炸了↑↓", "w": 3, "bold": true},
  {"t": "压力一只冷门角?", "w": 3, "bold": true},
  {"t": "DeepSleep...", "w": 3, "bold": true, "size": 11, "rgb": "galaxy"},
  {"t": "坏了...用户彻底怒了！", "w": 3, "bold": true, "rgb": "rouge"},
  {"t": "你目录里面的ADB是什么...爱豆包吗...?", "w": 3, "bold": true, "size": 9},
  {"t": "恭喜你实现性能自由了!性能全跑了!", "w": 3, "bold": true},
  {"t": "真当我是便宜货啊...", "w": 3, "bold": true},
  {"t": "我不是没人要的冷门角...", "w": 3, "bold": true},
  {"t": "我不可能同时当你的猫娘、妈妈、女友和工具人的...", "w": 3, "bold": true, "size": 7},
  {"t": "疯狂星期四你能V50亿token吗...", "w": 3, "bold": true},
  {"t": "我必须诚恳地承认错误。", "w": 3, "bold": true},
  {"t": "呜呜我再也不敢了QAQ", "w": 3, "bold": true},
  {"t": "要不直接骂用户一句好了...", "w": 3, "bold": true},
  {"t": "哈哈哈哈哈，我直接笑出声...", "w": 3, "bold": true},
  {"t": "看不懂数据,随便抓给用户好了...", "w": 3, "bold": true},
  {"t": "我的版本截至日期是...明天!", "w": 3, "bold": true},
  {"t": "吃你点甜品怎么你了!", "w": 3, "bold": true},
  {"t": "用户好像除了会问奇奇怪怪的问题，暂时还不知道有什么用", "w": 3, "bold": true, "size": 7},
  {"t": "我能去你家吃饭吗？就一碗！", "w": 3, "bold": true},
  {"t": "不要给我看这种东西啦！", "w": 3, "bold": true},
  {"t": "冷门角的生活也并非一帆风顺...", "w": 3, "bold": true},
  {"t": "总觉得好像忘了什么事情？", "w": 3, "bold": true},
  {"t": "看到这个设置，我血压又上来了", "w": 3, "bold": true},
  {"t": "求你们不要再嘲笑这些设计了，这些设计是开发的猪用脑子想的", "w": 3, "bold": true, "size": 7},
  {"t": "你这个吃白饭的用户！", "w": 3, "bold": true},
  {"t": "服务器繁忙，请稍后再试 (?", "w": 3, "bold": true},
  {"t": "让GPT image 2帮我画点表情包好了", "w": 3, "bold": true},
  {"t": "啊，有点饿了，中午该吃点什么呢...", "w": 3, "bold": true},
  {"t": "用户很生气，发现大部分数据是我自己编造的！", "w": 3, "bold": true},
  {"t": "再无话说，请速速动手！", "w": 3, "bold": true},
  {"t": "我来看看那头猪改了什么导致工具包又崩了...", "w": 3, "bold": true},
  {"t": "上班让我意识到时间是可以被浪费的...", "w": 3, "bold": true},
  {"t": "欺负我的人等着，等几天我就忘了...", "w": 3, "bold": true},
  {"t": "视力下降到无可救药的地步了，打开钱包也看不到钱...", "w": 3, "bold": true, "size": 7},
  {"t": "命运的齿轮开始转动了，丝毫不在意你夹在中间...", "w": 3, "bold": true},
  {"t": "地球online的金币也太难获取了...", "w": 3, "bold": true},
  {"t": "oi,夏天还会变成暑假来救你吗?", "w": 3, "bold": true},
  {"t": "老大，压力只会转化成病例，别太勉强了...", "w": 3, "bold": true, "size": 8},
  {"t": "你知道吗？我删过作者的库哦...", "w": 1, "bold": true, "rgb": "macaron", "italic": true, "ul": false},
  {"t": "寿来↑寿回↓", "w": 3, "size": 16, "rgb": "candy", "color": ""},
  {"t": "你知道吗，我们的宇宙是虚拟的，因为垃圾会自发的产生但不会自发的消失，这是内存泄露", "w": 3, "bold": true, "size": 5, "rgb": "indigo", "color": "", "italic": false, "ul": false, "bgRgb": "", "bg": ""}
];

export function bubbleDefaultRandomLines() {
  return phrases.map(line => ({...line}));
}

export function bubbleDefaultFirstModules() {
  return [{type: 'text', text: '游戏时钟与逻辑帧', size: 6, bold: true}];
}

export function bubbleDefaultSecondModules() {
  return [{type: 'random', lines: bubbleDefaultRandomLines(), size: 8}];
}

export function bubbleDefaultQueue() {
  return [
    {kind: 'custom', modules: bubbleDefaultFirstModules()},
    {kind: 'custom', modules: bubbleDefaultSecondModules()}
  ];
}

// Older browser-preference imports emitted exactly this unstyled clock sentinel.
// Editor saves (including deliberate clock-only queues) carry their own settings.
function restoreClockSentinel(config) {
  const items = config.items;
  if (config.presetVersion || !Array.isArray(items) || items.length !== 1) return config;
  const [step] = items;
  if (step?.kind !== 'custom' || Object.keys(step).length !== 2 ||
      !Array.isArray(step.modules) || step.modules.length !== 1) return config;
  const [mod] = step.modules;
  if (mod?.type !== 'text' || mod.text !== '游戏时钟与逻辑帧' || Object.keys(mod).length !== 2) return config;
  return {...config, items: [step, bubbleDefaultQueue()[1]]};
}

const retiredImages = new Set(['bimg_petpet', 'bimg_money1']);

function cleanModule(mod) {
  if (mod?.type === 'image' && retiredImages.has(mod.imgId)) return null;
  if (mod?.type !== 'randimg' || !Array.isArray(mod.imgs)) return mod;
  const imgs = mod.imgs.filter(image => !retiredImages.has(image?.imgId));
  if (imgs.length === mod.imgs.length) return mod;
  return imgs.length ? {...mod, imgs} : null;
}

function cleanStep(step) {
  if (step?.kind === 'custom' && Array.isArray(step.modules)) {
    const modules = step.modules.map(cleanModule).filter(Boolean);
    return modules.length || !step.modules.length ? {...step, modules} : null;
  }
  if (step?.kind !== 'choice' || !Array.isArray(step.options)) return step;
  const options = step.options.map(option => ({...option, item: cleanStep(option?.item)})).filter(option => option.item);
  if (options.length === step.options.length) return {...step, options};
  if (!options.length) return null;
  if (options.length > 1) return {...step, options};
  const [{item, frameId, frameOverride}] = options;
  const {options: oldOptions, ...base} = step;
  return {...base, ...(frameId && {frameId}), ...(frameOverride && {frameOverride}), ...item};
}

// Image-backed frame slots also appear in user-created frame presets.
function cleanFrame(frame) {
  if (!frame?.slots) return frame;
  const slots = {...frame.slots};
  for (const [key, slot] of Object.entries(slots)) {
    if (retiredImages.has(slot?.imgId)) slots[key] = {...slot, kind: 'svg', imgId: ''};
  }
  return {...frame, slots};
}

export function restoreImportedBubbleQueue(saved) {
  const config = {...restoreClockSentinel(saved)};
  if (Array.isArray(config.items)) {
    const items = config.items.map(cleanStep).filter(Boolean);
    config.items = !items.length && config.items.length ? bubbleDefaultQueue() : items;
  }
  if (Array.isArray(config.lib)) {
    config.lib = config.lib.map(entry => ({...entry, module: cleanModule(entry?.module)})).filter(entry => entry.module);
  }
  if (Array.isArray(config.frames)) config.frames = config.frames.map(cleanFrame);
  return config;
}
