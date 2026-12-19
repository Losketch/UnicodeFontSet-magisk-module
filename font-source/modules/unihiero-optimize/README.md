# unihiero-optimize 2.1.0

用于静态 UniHieroglyphica.ttf。依赖工作流已有的 FontTools 与 FontForge CLI。
Python 入口调用同目录的 FontForge 脚本。
simplify 为 0 到 2 之间的数，默认 0.5。遍历全部非空简单字形，按 GID 回写。
保留多轮简化、起点与轮廓规范化、方向修正和取整。避免对 B8A 等字形执行
曾触发 FontForge 求交错误的 removeOverlap。仅采用编码更小、包围盒各边
变化不超过 2 个字体单位、有向面积变化不超过 1% 的候选。不能保证局部细节完全一致。

无论 simplify 取值多少，都会移除全字体的 TrueType 提示、相关设备表和冗余的
隐式曲线中点。小字号渲染可能变化。保留字形顺序、映射、水平度量和布局表，
并将分发版的字体家族名设为 UFS Egyptian，PostScript 名为 UFSEgyptian-Regular。
输出文件为 UFSEgyptian-Regular.ttf。上游下载地址、版权、作者和许可记录保持原样。
上游 OFL 保留 UniHieroglyphica 名称。修改版使用 UFS Egyptian，保留原版权和许可记录。

在仓库根目录安装好依赖后运行以下命令。

~~~sh
python -m unittest discover -s font-source/modules/unihiero-optimize/tests
echo '{"simplify":0.5}' > /tmp/ufs-options.json
python tools/python/font_modules.py run --id unihiero-optimize --env-dir /tmp/ufs-env --input UniHieroglyphica.ttf --output UFSEgyptian-Regular.ttf --options-json /tmp/ufs-options.json
~~~
