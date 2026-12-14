<div align="center">

# 🏝️ Local Screen Copilot

### **A Living AI Companion Inside Your MacBook Notch**
**长在 Mac 刘海里的本地多模态桌面助手 — 100% 隐私离线 · 懂你的屏幕 · 记得住你 · 还能帮你动手**

<p>
  <img src="https://img.shields.io/badge/macOS-Apple%20Silicon-000000?style=for-the-badge&logo=apple&logoColor=white" alt="macOS Apple Silicon" />
  <img src="https://img.shields.io/badge/Speed-50%2B%20tok%2Fs-10B981?style=for-the-badge" alt="50+ tok/s" />
  <img src="https://img.shields.io/badge/Privacy-100%25%20Local-6366F1?style=for-the-badge" alt="100% Local" />
  <img src="https://img.shields.io/badge/License-MIT-F59E0B?style=for-the-badge" alt="MIT License" />
</p>

<br />

<img src="assets/notch-compact.png" width="460" alt="Compact Notch Mode" />

*平时静静隐身在你的 MacBook 刘海两侧：左耳呼吸状态点，右耳实时生成速率，几乎零打扰、静止时 0 GPU。*

<br />

<img src="assets/notch-expanded.jpg" width="820" alt="Expanded Dynamic Island Reading Paper" />

*点一下刘海丝滑展开：直接结合你正在看的论文、代码或网页给出总结与建议，底部输入框随时发问、随时指挥它干活。*

</div>

---

## ✨ 为什么做它？

用本地大模型最爽的瞬间，不是打开一个网页聊天框复制粘贴，而是 **它就在屏幕最上方陪你一起看、一起想、一起干活**——而且你的屏幕画面、聊天记录和私人记忆 **永远不会离开这台 Mac**。

| 体验 | 它能为你做什么 |
| :--- | :--- |
| 🏝️ **原生刘海无缝融合** | 纯黑外翻内凹耳翼贴合 MacBook 物理刘海，不抢窗口焦点；点击展开、按 `Esc` 立刻缩回隐身 |
| 👀 **只看你正在忙的窗口** | 哪怕同时平铺 5 个窗口或拖到副屏，也只聚焦你当前活跃的那一扇窗，清晰且不偷窥旁边聊天 |
| ⚡ **动口就能帮你动手** | 在灵动岛里直接输入指令（如查网页、填表、计算、发微信草稿），自动在后台无感执行，尽量不抢你鼠标 |
| 🧠 **越用越懂你的长短期记忆** | 自动记住你正在推进的项目、常用联系人和偏好，并沉淀成可读可改的 `MEMORY.md`，普通刷屏噪音绝不乱记 |
| 🔋 **极度克制，护电池** | 画面静止时 **0 GPU**；本地模型一关，灵动岛自动优雅退场；想更省电还能一键切到云端 API |

---

## ⚡ 为什么 32GB Mac 也能跑到 50+ tok/s？（推荐本地模型）

本项目默认围绕 **Apple Silicon（实测 M5 32GB）** 调优，推荐黄金组合：

- **推荐模型**：[`mlx-community/Qwen4-35B-A3B-oQ3e-mtp`](https://huggingface.co/mlx-community/Qwen4-35B-A3B-oQ3e-mtp)
  - **轻量又聪明**：35B 稀疏 MoE 架构，每次推理仅激活 ~3B 参数，同时完整保留了 **未量化的 BF16 视觉编码器**，看屏幕小字和论文图表依然清晰；
  - **32GB 内存轻松装下**：混合 3-bit `oQ3e` 量化（磁盘约 **29 GiB**），配合 `oMLX` 的 **SSD N-gram Offload** 把 12.8 GB 查表留在 SSD，常驻内存仅需 **~17.7 GiB**；
  - **丝滑提速秘诀**：在 [oMLX](https://github.com/jundot/omlx)（`>= v0.8.6`）中开启 **MTP Draft Depth = 2**（内置多词预测头，命中率 80%+）与 **原生 FP16 激活**，在普通 32GB Mac 上实测可达 **50+ tok/s**，首字响应仅 **~0.3 秒**。

> 💡 如果你用的是 16GB/24GB Mac，或者想彻底零本地显存占用，也可以随时通过下方 `provider.json` 切换到任意云端多模态 API。

---

## 🚀 30 秒上手

### 环境准备
- Apple Silicon Mac（带 Xcode Command Line Tools）
- Python 3.11+
- 本地模型引擎（如 [oMLX](https://github.com/jundot/omlx) 跑 `Qwen4-35B-A3B`）**或** 任意 OpenAI 兼容多模态 API
- 桌面控制驱动：[cua-driver](https://github.com/trycua/cua) + [pi](https://github.com/earendil-works/pi)

### 一键安装 & 启动

```bash
git clone https://github.com/illimit3/local-screen-copilot.git
cd local-screen-copilot
pip install -r requirements.txt
chmod +x install.sh scripts/cua-wechat-draft
./install.sh
```

之后在任意终端里，只需记住这 4 个词：

```bash
copilot-on       # 🏝️ 唤醒刘海灵动岛 + 主动守望
copilot-status   # 📊 查看运行状态与最近观察
copilot-memory   # 🧠 查看它记住了你什么（长短期记忆）
copilot-off      # 🌙 一键收工，彻底清零后台占用
```

---

## ☁️ 想更省电？随时切云端 API

不想一直开着本地大模型吃内存？打开 `~/.config/screen-copilot/provider.json`，填上任意 OpenAI 兼容多模态 API（如阿里云百炼、OpenRouter、OpenAI 或实验室自己的服务器），**改完立刻生效，无需重启**：

```json
{
  "mode": "auto",
  "local": {
    "base_url": "http://127.0.0.1:8000",
    "api_key": "omlx",
    "model": "Qwen4-35B-A3B-oQ3e-mtp"
  },
  "api": {
    "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "api_key": "sk-your-key",
    "model": "qwen-vl-max"
  }
}
```

- **`"local"`**（默认）：100% 本地离线；本地模型一停，灵动岛 10 秒内自动关闭。
- **`"api"`**：纯云端模式，完全不启动本地模型，笔记本零发热。
- **`"auto"`**：本地开着就用本地免费跑，关了本地自动无缝切云端接力。

---

## 🧩 怎么玩最爽？

- **读论文 / 看长文**：直接在浏览器打开 PDF，点开刘海问一句 *「用三句话总结这篇论文的核心创新」*；
- **写代码 / 排报错**：终端报错时它会自动看一眼并给出排查提示，平时正常写代码绝不打扰；
- **跨软件小帮手**：直接输入 *「在微信给张三填个草稿：晚上七点开会」* 或 *「帮我在 Chrome 里找一下这个项目的 GitHub」*；
- **管理记忆**：随时运行 `copilot-memory` 查看它沉淀的长期记忆，不满意可以 `copilot-memory clear-all` 一键清空。

---

<div align="center">

Made with ❤️ on Apple Silicon · Licensed under **MIT**

</div>
