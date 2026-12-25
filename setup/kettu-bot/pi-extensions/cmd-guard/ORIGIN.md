来源仓库：gthubtom1/agent-plugins
来源路径：plugins/pi/cmd-guard
来源 commit：78d5e19a5cbd1f14c80fbeb7ea58b3869ce4c051
版本：2.2.0
许可证：MIT

仅修改 cmd-guard.rules.json 的超时预算值：
- defaultTimeout：120 → 600 秒
- probeTimeout：30 → 60 秒
- analysisTimeout：120 → 900 秒
- heavyTimeout：600 → 3600 秒
- scanTimeout：180 → 300 秒
- maxTimeout：1800 → 14400 秒