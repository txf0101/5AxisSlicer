# 四个模型的离线切片示例

以下模型、原始 G-code 与软件生成的离线对照代码放在各示例目录。[English example index](README.en.md)。原始代码用于路径对照。表中的新代码是保存时参数下的离线结果；用当前模型、喷嘴或装夹重新切片时，应以本次生成的 Warning/Error 和回读为准，不能沿用旧结果的导出资格。本项目正在测试并持续完善；示例参数和打印效果以用户设备的实际调试结果为准。上机调试前请核对轴定义、装夹、喷嘴、控制器宏和路径安全。

| 示例 | STEP 模型 | 原 G-code | 新离线 G-code |
| --- | --- | --- | --- |
| 弯管 | [弯管新.stp](pipe2/弯管新.stp) | [弯管.gcode](pipe2/弯管.gcode) | [v5](pipe2/弯管_新算法_离线检查_20260921_v5.gcode) |
| 球形 NEU 校徽 | [球形测试件.STEP](球形NEU校徽/球形测试件.STEP) | [NEU校徽划线.gcode](球形NEU校徽/NEU校徽划线.gcode) | [新代码](球形NEU校徽/球形NEU校徽_新算法_离线检查_20260921.gcode) |
| 叶轮 | [叶轮.stp](叶轮/叶轮.stp) | [叶轮完整.gcode](叶轮/叶轮完整.gcode) | [新代码](叶轮/叶轮_新算法_离线检查_20260921.gcode) |
| 三叶扇 | [Supportless_sample.stp](三叶扇/Supportless_sample.stp) | [EXAMPLE.gcode](三叶扇/EXAMPLE.gcode) | [新代码](三叶扇/三叶扇_新算法_离线检查_20260921.gcode) |


新加入的 `.gcode` 由 Git LFS 保存。安装 Git LFS 后运行 `git lfs pull` 才能取得文件内容。

## 波浪曲面外形参考模型

新增 [波浪曲面](波浪曲面/README.md)：根据视频近似建模，包含 [SolidWorks 原生零件](波浪曲面/波浪曲面.SLDPRT)、[STEP](波浪曲面/波浪曲面.STEP) 和实际几何预览。采用估计尺寸，外径 110 mm、总高 68 mm，保留原生放样切除特征。2026-10-01 已完成文件重开和单实体有效性检查；本例尚无切片结果与 G-code。
