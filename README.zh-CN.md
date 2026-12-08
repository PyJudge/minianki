# miniAnki

[English](README.md) | [한국어](README.ko.md) | [日本語](README.ja.md) | **简体中文** | [Español](README.es.md)

**把你的小型电子阅读器变成 Anki 背卡机。**

有了 miniAnki，你可以在 Xteink 电子阅读器（X3、X4、X4 Classic、X4 Pro）上学习 Anki 牌组。只要和电脑上的 Anki
同步一次，就能离线学习，想学多久都行。再同步一次，阅读器上的学习记录就会回到 Anki，就像直接在 Anki 里学过一样。

<p align="center"><img src="docs/media/study.gif" alt="在 X4 Pro 上学习" width="260"></p>

## 特点

- **原样使用你的牌组。** 在 Anki 中选好牌组，卡片、图片和复习安排都会一起带过来。
- **离线学习。** 只有同步时才需要 Wi-Fi 或 USB 数据线。
- **与 Anki 相同的调度器。** Anki 26.09.5 的调度器（包括 FSRS 6.6.2）直接运行在阅读器上。
  复习间隔已与 Anki 引擎对照验证，每日上限和卡片顺序也遵循 Anki 的规则。
- **安全同步。** 按照与 Anki 同步相同的规则合并记录，合并前会先备份你的集合。
  之后的 AnkiWeb 同步照常进行。
- **只发送有变化的内容。** 第一次同步之后，只把有变化的牌组重新发送到阅读器。插件会保留阅读器牌组的备份，
  可用 `Tools > miniAnki: Restore the reader from a backup...` 恢复。

<p align="center"><img src="docs/media/sync.gif" alt="与 Anki 同步" width="640"></p>

## 安装

1. **固件**：从[最新发布](../../releases/latest)下载适合你阅读器的文件。

   | 阅读器 | 文件 |
   |---|---|
   | X4 Pro | `miniAnki-<version>-crosspoint<base>-x4pro.bin` |
   | X4 Classic (X4C) | `miniAnki-<version>-crosspoint<base>-x4c.bin` |
   | X4 | `miniAnki-<version>-crosspoint<base>-x4.bin` |
   | X3 | `miniAnki-<version>-crosspoint<base>-x3.bin` |

   `<base>` 是 miniAnki 所基于的 CrossPoint Reader 版本。用 Chrome 或 Edge 打开
   https://crosspointreader.com/#flash-tools ，选择你的阅读器，然后在 `Custom .bin` 中选择下载的文件。
   SD 卡上的书不会被删除。
2. **Anki 插件**：双击 `minianki-<version>.ankiaddon`（或通过 `Tools > Add-ons > Install from file...` 安装），
   然后重启 Anki。
3. **时钟**：在阅读器的 `Settings > System > Clock` 中设置时区，并点一次 `Sync Clock Now`。

固件和插件请使用同一个发布版本（同步时插件会检查）。

## 使用方法

1. 在阅读器上打开 `miniAnki` > `Menu` > `Connect to computer`（Wi-Fi 或 USB 驱动器）。
2. 在 Anki 中打开 `Tools > miniAnki: Sync with the reader...`。在 `Device` 中选择阅读器型号，再选择 Wi-Fi
   或 SD 卡文件夹。勾选要放到阅读器上的牌组，然后点 `Sync`。
3. 在阅读器上学习。随时可以再次同步。

### 在阅读器上学习

卡片界面底部有 `Menu · Undo · Again · Good`，Again 和 Good 上方会显示下次复习的间隔。

| 操作 | X4 Pro（触屏） | X3、X4、X4 Classic（按键） |
|---|---|---|
| 显示答案 | 任一侧键，或点击卡片 | `Again` 或 `Good` 键 |
| Again | 左侧键，或点击 `Again` | 底部第 3 个键 |
| Good | 右侧键，或点击 `Good` | 底部第 4 个键 |
| 撤销 | 点击 `Undo` | 底部第 2 个键 |
| 菜单（旗标、删除笔记、退出牌组） | 点击 `Menu` | 底部第 1 个键 |
| 滚动较长的卡片 | 上下滑动 | 上、下侧键 |

没有可学的卡片时，`Again` 和 `Good` 都显示为 `Exit`，按下即返回牌组列表。
`Menu` 会打开菜单（有可撤销的操作时可撤销，退出牌组）。

<p align="center"><img src="docs/media/buttons.gif" alt="在 X4 Classic 上用按键学习" width="260"></p>

在按键式阅读器的牌组列表中，用侧键选择牌组，按 `Confirm` 打开。按 `Left` 打开菜单（连接电脑、卡片字体和字号、
打乱顺序、删除牌组），按 `Back` 返回主页。

### New and missed

牌组列表中的 `New and missed` 可以把今天的卡片再练一遍：包括今天按过 Again 的卡片和今天第一次学习的新卡片，
同步前在 Anki 中学过的也算在内。练习不会改变任何复习安排。按 Again 的卡片会再次出现，按 Good 的卡片会被移出，
两者都可以用 Undo 撤销。中途退出后，下次会从剩下的卡片继续。打开 `Menu > Shuffle new & missed` 后，每一轮都会打乱顺序。

## 限制

- **不播放音频和视频。**
- 数学公式（MathJax）以相近的 Unicode 字符显示。阿拉伯文以及天城文（印地语）、泰文、高棉文等复杂文字无法显示。
- 不支持筛选牌组。牌组选项请在 Anki 中修改，而不是在阅读器上。
- 阅读器不使用 Anki 的负载均衡（load balancer），因此到期日可能在随机浮动（fuzz）范围内相差一两天。
- 请不要在阅读器上使用 `Settings > OTA update`，否则 miniAnki 会被原版 CrossPoint Reader 替换。

## 构建

请参阅 [docs/BUILD.md](docs/BUILD.md)（英文）。

## 致谢与许可

- 固件（`firmware/`）是 [CrossPoint Reader](https://github.com/crosspoint-reader/crosspoint-reader) 的分支，
  使用了 [FreeInk SDK](https://github.com/Free-Ink/freeink-sdk)（二者均为 MIT 许可）。
- 调度器移植自 [Anki](https://github.com/ankitects/anki)（AGPL-3.0-or-later）。
- miniAnki 是独立项目，与 Anki 和 Xteink 无关。

---

如果 miniAnki 对你的学习有帮助，请在 GitHub 上点个 ⭐，这能让更多人找到这个项目。
