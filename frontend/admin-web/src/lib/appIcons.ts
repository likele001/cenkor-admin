// 应用图标归一化：manifest 里的 icon 可能是 emoji、图片 URL，
// 也可能是 Element Plus / Material 的图标名（Document、Tickets…）。
// 后者直接当文本渲染会显示成一个大单词，这里统一映射成 emoji。

const ICON_MAP: Record<string, string> = {
  Document: '📄',
  Comment: '💬',
  DataLine: '📈',
  Tickets: '🎫',
  Histogram: '📊',
  Files: '🗂️',
  Cpu: '🧠',
  Odometer: '⏱️',
  Money: '💰',
  Briefcase: '💼',
  Warning: '⚠️',
  Box: '📦',
  Bell: '🔔',
  Coin: '🪙',
  Monitor: '🖥️',
  PieChart: '🥧',
  Scissors: '✂️',
  Timer: '⏱️',
  Grid: '🔲',
  Stamp: '🧪',
  Message: '✉️',
  Calendar: '📅',
  Printer: '🖨️',
  Avatar: '👤',
  UserFilled: '👤',
  Cog: '⚙️',
  Coffee: '☕',
  Connection: '🔗',
  Lock: '🔒',
  Camera: '📷',
  Share: '🔗',
  Tools: '🛠️',
  Plug: '🔌',
  ChatDot: '💬',
  DataBoard: '📋',
  DocAdd: '📄',
  User: '👤',
  Aim: '🎯',
  Search: '🔍',
  Receipt: '🧾',
  Ruler: '📏',
  Brush: '🧽',
  Shop: '🏪',
  Operation: '🎛️',
  BookOpen: '📖',
  Shield: '🛡️',
  Package: '📦',
  Sort: '↕️',
  Iphone: '📱',
  Link: '🔗',
  Wrench: '🔧',
}

export function appIconText(icon?: string | null): string {
  const s = (icon || '').trim()
  if (!s) return '📦'
  if (/^(https?:\/\/|\/)/i.test(s)) return '📦'
  if (ICON_MAP[s]) return ICON_MAP[s]
  // emoji 或很短的符号原样显示；其余长单词一律退回中性图标
  return [...s].length <= 2 ? s : '📦'
}
