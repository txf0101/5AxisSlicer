# 四个模型的五轴切片示例

以下原生 `.stp` / `.STEP` 模型放在各示例目录。[English example index](README.en.md)。历史大型 `.gcode` 离线导出文件已从仓库移除以精简体积；可直接在 **5AxisSlicer** 中导入下列模型重新切片与仿真。上机调试前请核对轴定义、装夹、喷嘴、控制器宏和路径安全。

| 示例 | STEP 模型 |
| --- | --- |
| 弯管 | [弯管新.stp](pipe2/弯管新.stp) |
| 球形 NEU 校徽 | [球形测试件.STEP](球形NEU校徽/球形测试件.STEP) |
| 叶轮 | [叶轮.stp](叶轮/叶轮.stp) |
| 三叶扇 | [Supportless_sample.stp](三叶扇/Supportless_sample.stp) |

## 波浪曲面外形参考模型

新增 [波浪曲面](波浪曲面/README.md)：根据视频近似建模，包含 [SolidWorks 原生零件](波浪曲面/波浪曲面.SLDPRT)、[STEP](波浪曲面/波浪曲面.STEP) 和实际几何预览。采用估计尺寸，外径 110 mm、总高 68 mm，保留原生放样切除特征。2026-10-01 已完成文件重开和单实体有效性检查；本例尚无切片结果与 G-code。
