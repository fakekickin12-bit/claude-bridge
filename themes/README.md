# 主题包

一个主题包是一个文件夹（或把这个文件夹压成的 .zip），里面有一个 `theme.json` 和它用到的文件。
主题包一起更换配色、图标、背景图片、窗口图标和新回复提示音，不需要更新程序。

## 使用

- 随程序提供的主题包在这个 `themes` 文件夹里：圣诞、春节、智能体、动漫、液态玻璃。
- 自己的主题包放在数据目录的 `themes` 文件夹里（「设置 → 外观 / 主题 → 打开主题文件夹」），
  或用「导入主题包…」选择 .zip。同名的主题包会整体替换旧的。
- 在「设置 → 外观 / 主题 → 主题包」里选择后保存即可。手机网页在「外观」列表里选择同一批主题包。

## theme.json

```json
{
  "name": "圣诞",
  "description": "一句话说明",
  "mode": "light",
  "accent": "#B3261E",
  "colors": {"window": "#EEF3F6", "heading": "#7A1B16"},
  "background": "background.svg",
  "app_icon": "app-icon.svg",
  "icons": {"send": "M4 11h16v9H4Z", "bell": "bell.svg"},
  "chime": [[659.25, 0.12], [659.25, 0.12], [659.25, 0.24]],
  "sound": "reply.wav"
}
```

- `name`、`mode`（`light` 或 `dark`）和 `accent`（`#RRGGBB`）决定基本外观，其余都可省略。
- `colors` 可覆盖：window、surface、inset、border、border_strong、text、muted、heading、control、menubar、menu、
  statusbar、terminal_bg、terminal_text、tab。文字颜色会自动调整到在所选底色上看得清。
- `background`：包内的图片，.svg .png .jpg .jpeg .webp .bmp。
- `icons`：图标名 → 24×24 网格上的 SVG 路径数据（随主题色着色），或包内的一个 .svg 文件（按原样显示，仅桌面端）。
  可用的图标名：connection terminal phone mic sliders info target wrench pulse window chat-plus chat folder monitor
  monitor-panes file-plus file-text history send copy refresh pencil paperclip translate bell contrast。
- `app_icon`：窗口和任务栏图标（.svg）。有新回复时任务栏图标始终是黄色的 Bridge 图标。
- `chime`：1–12 个 `[频率 Hz, 时长 秒]` 音符；`sound`：包内的 .wav 文件（有它时优先于 chime）。
  在「设置 → 提示音」选择「跟随主题」后使用。

- `style`：写 `"glass"` 时界面变成玻璃风格：透明的厚玻璃面板（亮边、向右下的投影、透出并柔化背景）、
  带彩色投影的胶囊按钮、白色胶囊控件、透明的输入区，回复区是一块彩色玻璃。
  `glass` 可设 `{"tint": "#FFFFFF", "second": "#22A391", "opacity": 22, "glow": ["#F7B9CC", "#B7A6F6", "#8FE1D8"]}`：
  玻璃里面的颜色、第二种按钮的颜色、玻璃颜色的浓度（10–95）、回复区彩色玻璃的三种颜色。
  用户可以在「设置 → 外观 / 主题 → 玻璃颜色」换成任意颜色；选深色时文字、菜单和输入区会自动改用浅色文字。
- `check_icon`：玻璃风格里勾选框的对勾（.svg）。

文件夹名只用小写字母、数字和短横线。包内只能有 .json .svg .png .jpg .jpeg .webp .bmp .wav .txt .md 文件。
