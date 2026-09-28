# 五轴运动仿真与受限修正使用说明

本页适用步骤 3—14 的离线参考实现。报告只覆盖作业中已绑定且具有有效碰撞几何的部件。当前真实总装的轴线、刚体组和 TCP 尚无实测数据；用默认 TCP 或目视绑定得到的结果会标记为未判定，不能据此认定实机路径安全。

## 打开与检查

在主窗口“切片”菜单打开“运动仿真”，载入 `simulation_job.json`。页面列出部件、关节与当前绑定；可以调整部件所属刚体、角色及平移偏置，也可以逐轴试动。改动后保存为新作业并重新检查。设置间隙后点击“检查”，后台任务运行期间可取消；新输入会使旧结果标为过期。

检查完成后，事件列表显示碰撞或间隙不足的部件、路径位置与 NC 行。点事件可跳到对应位置；滑块、播放、暂停和单步共用同一回放游标。视口中的几何仅用于定位，几何检查由独立服务计算，相机和回放速度不改变报告。结果目录的 `current.json` 指向版本化包；“重开结果”会校验包内文件哈希。

随附[解析碰撞作业](assets/motion_simulation/analytic_collision_job.json)可用于熟悉界面。其喷头和夹具是人为设定的球体，运动为 X 轴从 0 到 10 mm；预期有一处碰撞。它没有真实机床或打印路径资格。真实 STEP 的名义探针只检查 3 个名义绑定部件的一次合成 X +1 mm 运动；其结论为未判定。

## 脚本与 HTTP

在项目根目录、已安装本项目依赖的 Python 环境中运行：

```powershell
$env:PYTHONPATH='src'
python -m five_axis_slicer.simulation.cli run docs/guides/assets/motion_simulation/analytic_collision_job.json --output tmp/my_simulation
python -m five_axis_slicer.simulation.cli inspect tmp/my_simulation
```

命令行遇到碰撞会输出报告并返回非零退出码。HTTP 自动化路由提供 `/simulation/open`、`/simulation/run`、`/simulation/cancel`、`/simulation/state`、`/simulation/seek`、`/simulation/report`、`/simulation/reopen` 和 `/simulation/clearance`，仍由同一个领域服务生成报告。GUI、脚本和 HTTP 均需先确认作业资产路径及哈希有效。

## 结果含义

`passed` 表示本次报告的已声明检查范围内通过；`collision` 表示有实体接触；`clearance_violation` 表示未接触但低于用户设定的最小间隙；`indeterminate` 表示存在未绑定部件、默认或目视 TCP、未检查区间、未知 NC 等资格缺口；`incomplete` 表示任务取消。报告保留检查对、覆盖率、未判定项和事件。纯回转保持累计角度，不把一整圈当成零运动。

已支持 NC 的一致性检查只适用于生成路径及当前严格回读支持的离线方言。它会比较源路径、轴轨迹和 G-code 的模态、轴字、位移及工艺事件。未知宏、偏置或未标记运动不产生“NC 已验证”的结论；外部控制器时间和实机安全仍需另行验证。

已打印体以分段珠道几何近似，前一分段才参与当前接触检查。报告记录简化误差和未判定区间；近间隙、坏网格、缺失资产不应被解读为安全。视口在无图形环境下会降级为文字报告，原生 VTK/OpenGL 显示仍需现场界面复核。

## 无机床资产时的示意模式（步骤 8A）

在运动仿真页面选择“创建示意机床”，从已有路径作业取得来源与运动段，可调整喷头、滑块、平台和底座尺寸，并可选导入零件 STL。保存时会写入示意几何、参数文件和资产哈希。命令行也可用 `illustrative`，例如：

```powershell
python -m five_axis_slicer.simulation.cli illustrative tmp/source_job.json --output tmp/quick_job.json --dimensions tmp/dimensions.json --workpiece-stl tmp/model.stl --workpiece-unit mm
python -m five_axis_slicer.simulation.cli run tmp/quick_job.json --output tmp/quick_result
```

`dimensions.json` 的字段见 `IllustrativeDimensions`，单位为 mm。模型和机器都采用简化几何；默认 TCP 位于工具链接原点，未做实测。场景带 `nominal_unverified` 与 `default_unmeasured` 标记。即使全路径无接触，合成报告仍为 `indeterminate`（未判定）。它适合比较迭代方案，不提供真实机床避碰合格结论。

## 生成和接受修正候选（步骤 9—12）

界面中的修正面板可选择空移、姿态、装夹或工序顺序，显示每个候选的检查结论与原因。空移搜索有限抬升/绕行模板；沉积姿态只在明确给定的角度公差内比较原姿态、贪心和图搜索；装夹搜索有限平移；顺序搜索最多六个连续工序块并检查依赖和已打印体承接。每个候选都重新检查全路径。没有可行候选时会列出失败原因，不自动扩大公差或修改沉积轮廓。

命令行示例：

```powershell
python -m five_axis_slicer.simulation.cli propose tmp/source_job.json --kind air --segment-index 1 --clearance-mm 1 --output tmp/proposals
python -m five_axis_slicer.simulation.cli propose tmp/source_job.json --kind posture --tolerance-deg 5 --offsets-deg -5 0 5 --output tmp/posture_proposals
python -m five_axis_slicer.simulation.cli propose tmp/source_job.json --kind placement --shifts-mm tmp/shifts.json --output tmp/placement_proposals
python -m five_axis_slicer.simulation.cli propose tmp/source_job.json --kind order --dependencies tmp/dependencies.json --output tmp/order_proposals
```

`shifts.json` 为三元平移数组，如 `[[5,0,0],[-5,0,0]]`；`dependencies.json` 为工序到前置工序数组的映射，如 `{"upper":["base"]}`。候选目录保存 `repair_proposals.json` 与各候选作业。接受时提供同一来源的 Toolpath、轴轨迹和喷嘴配置；新增空移需要原有成对回抽/补料事件，或显式给出回抽长度：

```powershell
python -m five_axis_slicer.simulation.cli accept tmp/proposals --index 0 --original-job tmp/source_job.json --toolpath tmp/toolpath.json --trajectory tmp/trajectory.json --nozzle tmp/nozzle.json --retract-mm 0.8 --output tmp/accepted
```

接受流程核对原始哈希和点位，重建 Toolpath、IK 轴轨迹和运动时间，再检查材料、整段运动与后处理 NC。独立回读会比较轴、位移和工艺事件；不一致则拒绝更新当前结果。成功后产生 `repair_<hash>` 版本目录及 `repair_manifest.json`，原报告标为过期。`offline_consistent` 和 `offline_check_passed` 只表示当前离线方言及场景输入通过；`release_passed` 保持 `false`。示意模式或默认 TCP 下几何结论仍为未判定，不能当作实机放行。

HTTP 还提供 `/simulation/illustrative`、`/simulation/propose`、`/simulation/candidates`、`/simulation/accept`，与桌面和命令行使用同一修正及仿真服务。

## 区间回放和帧导出（步骤 13）

先完成检查或重开结果，再在页面下部选择“全程”“时间”“工序”“层”或“NC 行”范围。时间输入使用结果清单中的秒数；工序、层输入使用来源登记的标识；NC 行输入起止行号。范围是起止位置之间的连续路径，重复出现同一工序时也包含其间经过的运动。可选 1×、8×、32×、64×、165×或自定义倍速。播放和导出都读取已有结果；倍速不会重新判定碰撞。若运动段没有可信时间，界面采用每段一秒的合成时间，并在导出清单中写 `synthetic_segment_time`。

设定 fps 和像素尺寸后点击“导出帧/视频”，选择输出目录。导出写入 `frames/frame_000000.png` 等图帧、`frame_times.csv`、`video_manifest.json` 和 `current_export.json`。首尾帧始终包含，清单记录来源、场景、检查结论、区间、时间资格、尺寸、倍速、帧数及每个文件的 SHA256。MP4 只有在本机找到可用 FFmpeg 且编码成功时才出现；本轮环境未找到 FFmpeg，示例包的状态为 `unavailable`，PNG 与清单仍可使用。取消导出不会更新旧的 `current_export.json`。点击“重开视频包”会逐文件核验哈希。

![原生 VTK 视口与碰撞事件](assets/motion_simulation/ui_zh_1280x720_top.png)

![区间、倍速及已重开的 PNG 帧](assets/motion_simulation/ui_zh_1280x720_export.png)

命令行可直接消费已保存的仿真结果，HTTP 则提供 `/simulation/video/export`、`/simulation/video/state`、`/simulation/video/cancel` 和 `/simulation/video/reopen`：

```powershell
python -m five_axis_slicer.simulation.cli video tmp/my_simulation --output tmp/my_video --range nc_line --from 12 --to 40 --speed 32 --fps 30 --width 1280 --height 720
python -m five_axis_slicer.simulation.cli video-inspect tmp/my_video
```

帧 k 的来源时刻为 `min(区间终点, 区间起点+k×倍速/fps)`。固定帧率 MP4 会让最后一帧再显示 `1/fps` 秒，因此其容器时长为 `帧数/fps`，可能比理想的 `区间时长/倍速` 多不足一帧；准确路径时刻以 `frame_times.csv` 为准。为限制磁盘和运行时间，单次最多输出 100000 帧。导出前应根据分辨率、fps 和区间确认所需空间；本阶段没有给出任意大路径的完成时间保证。

## 恢复、语言与验收范围（步骤 14）

主窗口切换中文或英文时，已打开的仿真页会更新主要控件、状态、导出和修正对话框。已检查 1280×720、1600×900、1920×1080 的双语原生视口；上方图片展示 1280×720 界面。小窗口可纵向滚动；导出按钮和修正控件仍可操作。检查运行中可取消；输入变化会使旧报告过期，须重查。导出运行中可取消，上一版结果包仍可重开。文件被更改、缺失或清单损坏时，重开会报错，不把损坏包当成有效结果。

四类既有产品（弯管、球形校徽、三叶扇、叶轮）已有路径/离线 NC 资料。它们的完整实机刚体分组、参考轴位与 TCP 尚无实测记录，因此本阶段没有把这些真实路径宣称为整机避碰通过。当前 B01—B16 验收为解析夹具及受限离线方言范围。控制器解释、现场动态、材料实际形状和设备安全还需对应标定与实验。
