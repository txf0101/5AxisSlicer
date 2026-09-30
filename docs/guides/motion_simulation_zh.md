# 五轴运动仿真与受限修正使用说明

本页适用步骤 3—14 的离线参考实现。报告只覆盖作业中已绑定且具有有效碰撞几何的部件。当前真实总装的轴线、刚体组和 TCP 尚无实测数据；用默认 TCP 或目视绑定得到的结果会标记为未判定，不能据此认定实机路径安全。

## 打开与检查

在 Tube 工作台完成“生成”后，可直接点击操作参数下方的“运动仿真检查（示意机床）”。软件会采用当前操作的轴轨迹、刀具长度和沉积参数，建立默认喷头、滑架、转台与底座，并将示意 TCP 放在安装点下方对应长度，自动进入仿真页并开始检查。顶部“返回 Tube 切片”可回到原操作；高级修正与视频控件收在页面底部。操作或制造设置改动后，需要重新生成路径才能再次检查。

长路径的这个快捷入口会从路径首尾及中间位置抽取最多 256 段组成快速扫描。页面显示“已检查段数/总段数”和比例；其余运动及中间已打印材料均未检查。报告中的“所选段覆盖率”只针对抽出的段，不能解释成整条路径覆盖率。作业和结果保存在系统临时目录的 `5AxisSclicer/simulation_sessions/` 下；需要长期保存时可另存作业或复制结果包。当前示意几何、默认 TCP、抽样缺口会保留为资格缺口，结论为“未判定”不表示可上机。

在主窗口“工具”菜单打开“运动仿真”，载入 `simulation_job.json`。页面列出部件、关节与当前绑定；可以调整部件所属刚体、角色及平移偏置，也可以逐轴试动。改动后保存为新作业并重新检查。设置间隙后点击“检查”，后台任务运行期间可取消；新输入会使旧结果标为过期。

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

`dimensions.json` 的字段见 `IllustrativeDimensions`，单位为 mm。模型和机器都采用简化几何；独立创建的示意机床默认 TCP 位于工具链接原点。Tube 一键入口会采用轨迹记录的刀具长度定位 TCP。两者都没有实测 TCP。场景带 `nominal_unverified` 与 `default_unmeasured` 标记。即使全路径无接触，合成报告仍为 `indeterminate`（未判定）。它适合比较迭代方案，不提供真实机床避碰合格结论。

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

## 底面工艺接触（2026-09-29 修正）

新建示意作业会区分挤出时喷嘴底面与珠道顶面的名义贴合，并单独显示“底面工艺接触区间”。侧壁/上部穿透及空移刮行仍检查；仅在证明整段无穿透且单端贴合时允许离开/接近端点接触。旋转区间或无法证明整段贴合时保留普通检查，近似珠道仍带未判定资格。Tube 珠道层厚方向现在跟随喷嘴轴向，与 TCP 半层高偏置一致。

已有作业和结果不会自动改写。要使用新建模，请从当前切片结果重新建立示意作业并检查；重开旧结果仍展示历史结论。接触规则及默认喷嘴均不能代替真实设备标定。

### 如何理解计数与本次验证范围

**精细复核补充（SIM09H）**：564 个报警下降段的终点，在项目名义喷嘴和渐变圆角珠道下仍有实体接触，应优先复核落点与接缝顺序；仅加大中途抬升量不能解决终点接触。挤出报警同时包含几何简化差异；24 个对象对的精细整段复核得到 7 对分离、16 对接触、1 对未判定。该诊断没有替换下述完整报告，也不能将单点无交集写成整段安全。详见[精细复核与处理清单](../reviews/2026-09-29_simulation_refined_geometry_review.md)。

“底面工艺接触区间”统计满足允许接触规则的配对区间，不等于独立物理接触次数，也不计为硬碰撞。碰撞事件、材料未判定区间和允许接触区间应分别阅读；碰撞为 0 且存在未判定项时，结论仍为未判定。

SIM09F 已完成 83 项程序回归及 321 段参考窗口复查。2026-09-29 的 SIM09G 随后完成整条 91,516 段及完整沉积历史重算：17,214 个碰撞事件，涉及 5,396 个路径段；1,282,081 个底面工艺接触区间；9,383,092 个材料未判定区间。旧报告的 485,803 个碰撞事件不能再作为当前结果。当前结论仍为“需复核 / 发现碰撞”；示意喷嘴、近似珠道及未实测 TCP 限制仍保留。

本轮真实桌面点击验证了重新生成、一键示意检查、返回 Tube、事件定位、播放/暂停/单步、检查取消、完整结果重开和中英文切换；修复换作业后残留旧回放位置的问题，相关 15 项回归通过。完整结果可定位到末段 91,515（从 0 编号），材料数为 86,718。本轮截图和逐项证据见 [SIM09G 复盘](../reviews/2026-09-29_simulation_full_gui_review.md)。上方的旧版本截图及三种窗口尺寸记录不作为本轮尺寸复测证据。

使用新规则的操作入口：在当前 Tube 操作重新生成有效路径，点击“运动仿真检查（示意机床）”，等待新检查完成，再查看碰撞、工艺接触和未判定统计。仅重开旧结果不会重新计算或更新旧结论。

2026-09-29 的一键入口建立 256/91,516（0.28%）快速作业，其 7 个碰撞事件不能代表全路径。2026-09-30 当前入口建立全部原始段，并按完整沉积历史调用共享检查服务。检查时显示已完成段数和完整分母，支持取消；原生页已实测 91,516 段作业的进度和取消。当前页面对至少 2,000 段的作业使用最多 4 个进程，每块恢复全部先前材料；带原生 CAD 句柄的输入保留串行检查。电脑实际点击已验证 4 进程启动、段数进度与取消恢复；完整检查结果仍待完成。

完整完成的分块保存在作业目录的 `simulation_checkpoints` 下。重跑相同输入、代码、依赖、分块和检查参数时可复用；未完成块重新检查。缓存校验失败会报错，取消不会发布部分结果。CLI 可用 `--workers`、`--chunks` 和 `--checkpoints` 指定执行与缓存位置。程序回归已核对跨块历史碰撞、合并边界、取消和恢复结果与串行结果一致；全路径结果仍须等待所有块完成。

旧全路径报告保留在 `docs/reviews/evidence/2026-09-29_sim_full_gui/full/simulation_results`，可用“重开结果”阅读。该报告使用旧几何，不作为当前路径通过依据。新几何的全路径复算和最终验收仍在进行；“所选段覆盖 100%”需结合原始段数及资格缺口判断。碰撞事件在运动类型或层边界处分开，方便按下降与挤出分别定位。

## 所选喷嘴与珠道几何（2026-09-30，修复进行中）

当前 Tube 新建作业使用 Setup 中所选喷嘴的完整 R-Z 外形。圆角珠道保留移动两端的宽度、层厚和层厚方向，并拟合指令材料体积；回放部分路径时裁切同一母体。旧作业继续使用其保存的几何版本，须重新建作业才能使用此次修正。

网格筛选仍使用实心外形代理。保存了所选轮廓的作业，对近距离历史珠道接入 OCCT 名义实体复核：喷嘴按 R-Z 旋转并减去直通喷孔，恒定法向珠道用保体积圆角截面放样。喷孔内部结构和轮廓无实测来源的限制继续保留；变化法向圆角实体已接入固定参数对应的构面，并核验母体、子块的拓扑、自干涉和名义体积；四类产品的全部材料与实际旋转曲线仍待验证。

正实体交集大于 `1e-9 mm³` 时记录碰撞见证点；仅相切或低于阈值的交集继续未判定。找到碰撞可提前停止该对象对，记录的参数点不表示完整穿入区间；判为整段分离仍须覆盖全区间。固定 24 对当前结果为 16 对碰撞、7 对整段分离、1 对未判定。四类模型的全路径验收仍未完成，历史完整报告不能证明新几何或新路径已通过。

## Freeform 完整 NC 作业（开发接口）

`simulation.freeform_bridge.job_from_freeform_nc` 接收生成路径、完整轴轨迹、保存的机床/喷嘴/控制器、NC 和输出位置；有热程序时还须提供相同热参数，有装夹时须提供相同 `T_workpiece_from_build`。它先执行 Own AC 严格回读，再解码全部空间 G1，包括 POINT 外的换料路线。可用 `simulation.job_io.save_job` 保存返回作业，再交给现有 CLI 或仿真页检查。该接口尚未接入 Freeform 一键按钮。

材料体积使用 NC 实际相对 E 指令，层厚方向按机床 FK 得到的物理喷嘴轴定义，材料中心在 TCP 下方半层高；CAD 面法向不能直接代替层厚方向。这是待产品覆盖验证的名义材料模型。首条指令前的未知轴位、站内挤出材料、执行器宏及完整产品几何资格仍保留；全空间指令已纳入不表示实机或碰撞验收通过。

此前的直线珠道 Freeform 作业采用 `rounded_ruled_v3`：按名义圆角母体拟合 NC 材料量，子块及部分回放使用同一母体的解析裁切体积，网格只作带误差界的筛选代理。实体复核采用自适应体积积分；无效或自干涉的母体继续未判定。旧 `rounded_ruled_v2` 作业保留原版本，重建后才能使用新模型。

当前 Freeform 开发接口默认使用 `rounded_curve_v4`，保存原 NC 命令的两端关节位和刀具长度，在材料出生时按关节插补假设经 FK 恢复曲线，并自适应细分完整道宽；默认几何误差界为 0.001 mm，原命令材料量按参数均匀分配。单元预算耗尽或几何无法解析时保留未判定。旧直线珠道作业继续保留 `rotary_deposition_centerline_chord_unqualified`，需要重新建作业才能使用曲线模型；开发接口显式设置 `curved_material=False` 也保留该限制。

曲线误差界与全量材料建模不代表覆盖、承接或完整避碰通过。控制器插补、供料与关节参数的关系及初始轴位仍需核对；四类模型的最终验收继续进行。


## 长路径首次定位与取消（2026-10-01）

定位到尚未构建的材料历史时，页面显示“正在构建完整材料历史”，保留上一幅完整画面。完成后再切换到所选段。点击“取消定位”回到上一位置；再次定位会复用已经构建的缓存。正在构建时暂停播放。

构建覆盖所选位置之前的全部原始材料命令，进度不表示碰撞检查通过。单个复杂曲线命令和最终网格装配仍可能等待。此功能不修改路径、NC或已有报告；视频导出仍逐帧构建完整材料。


## 管件楔形层与完整道宽（2026-10-01，修正中）

当前管件案例的全量边界审查发现：中心柱端点落在区域边界上，完整圆角珠道仍可能越出该边界。端点检查和层厚范围检查不能替代完整道宽、材料覆盖及承接验证。仅抬升喷嘴或调整姿态也不能保证修复：统一增高会改变材料量，转姿会影响底部贴合。修正后的路径、供料、轴轨迹和完整材料历史须重新验证；当前案例尚未通过最终避碰验收。


逐层转位候选正在验证：沿真实管轴切向建立共享层面，精确覆盖首尾，复用珠道供料和连接动作。当前默认切片尚未切换；候选须完成整段轴运动、完整历史碰撞及NC复核后再接入。个位数微米的名义层间间隙记录为工艺误差，后续用流量标定或实测复核；这项处理不改变喷嘴实体碰撞的判据。
