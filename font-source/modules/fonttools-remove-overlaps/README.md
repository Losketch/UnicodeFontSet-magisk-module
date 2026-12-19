# fonttools-remove-overlaps 1.0.0

对单个静态 CFF 或 glyf 字体合并重叠轮廓。拒绝可变字体和 CFF2。当前只为 UFSZeroExt.otf 启用，唯一可选参数为 `backend = "pathops"`，缺省值相同。目录内的 run.py 可独立运行，需要 Python 3.11+、fonttools 4.61.1 和 skia-pathops 0.9.2。

```bash
printf '{}\n' > options.json
python run.py --input in.otf --output out.otf --options-json options.json
python -m unittest discover -s tests
```

输入和输出必须是不同文件。使用 `TTFont(..., recalcTimestamp=False)` 和 `fontTools.ttLib.removeOverlaps.removeOverlaps(font, removeHinting=False, ignoreErrors=False, removeUnusedSubroutines=True)`。不做额外的曲线简化、格式转换、子集化或映射修改。处理过的字形仍可能失去提示，CFF 子程序和压缩方式可能变化。

保存后重新打开，比较全部 Unicode cmap（含变体选择序列）、最佳映射、字形顺序和数量、UPM、水平及已有的垂直 advance、布局表集合和 name 记录。逐个比较轮廓，空轮廓状态不能改变。边界变化超过 2 个字体单位或非零填充面积相对差超过 1% 时失败。另在原边界内按 32×32 网格比较填充，差异点周围 ±1 单位的九点全部不同时失败。网格用于检测内部缺失，不能证明所有像素相同。专属测试构造两个交叠矩形和一个反向内孔，要求合并后三条轮廓变为两条且内孔仍为空。

## 实测

Windows，CPython 3.12.8，以上固定依赖。生产输入为 OTTO、CFF1、UPM 1000，无 glyf、CFF2、fvar、vmtx、GDEF、GSUB 或 GPOS。两变体与重复构建结果一致。

| UFSZeroExt.otf | 字节 | SHA-256 |
| --- | ---: | --- |
| 原件 | 485900 | `9c6d70e07283c44db396697dda0d818359ff2149b6261c1d807eed3fe3688dae` |
| 成品 | 481984 | `b814e5c8e46915efa27e2424b43b28cf066a4690a455a334e95caec2c1e29b32` |

减少 3916 字节（0.806%）。1910 个字形中 1644 份 CFF CharString 字节改变，解码后 1572 份路径指令序列改变。全局和局部子程序数前后均为零，均未发现 stem 或 mask 指令，BlueValues 保留。最大边界偏移 0.400024 单位，最大面积相对差 0.31302%。完整 cmap 表字节一致，最佳映射 1908 项不变，字形顺序、hmtx、name 及 head.modified 均一致。验收依据是上述内容检查，体积变化仅作记录。

原件的版权、名称和 OFL 声明保留。所查字体版权记录和随附许可未见指定的保留字体名。维护者更换原件后应按 [OFL 第 2、3 条](https://openfontlicense.org/open-font-license-official-text/) 复核版权声明、保留名及修改分发授权，待确认时沿用仓库的许可审核流程。
