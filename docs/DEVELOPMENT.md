# 构建与测试 / Build and Test

## 发布配置

`release.toml` 是框架版本、Unicode 目标版本和 Variant API 门槛的唯一真源。仓库中的 `module/module.prop` 是 `SOURCE` 占位哨兵，不对应任何 Variant，也不可直接安装；CI/构建流程会用 `tools/python/release_metadata.py` 生成带 `buildState=built` 的最终 `module.prop` 和 update JSON。

字体来源与许可证 URL 维护在：

```text
font-source/font-sources.toml
```

构建时会把每只字体的许可文本下载为 `module/META-INF/licenses/LICENSE-<font stem>`。字体二进制允许跟随上游变化；每次构建生成 SHA-256 manifest，而不是锁定上游字体版本。

## 构建期字体预处理

在仓库根目录执行。需要 Python 3.11+（含 tomllib、venv 和 pip）。静态检查只用标准库。通用测试和运行处理链需要基础 venv。以下命令适用于 Ubuntu 24.04，Windows 可用 `Scripts/python.exe` 替换 `bin/python`。本地验收用 CPython 3.12.8 和 FontForge CLI 20251009。CI 输出实际运行时版本。

```bash
set -eu
python3 -m compileall -q tools/python
python3 tools/python/validate_repository.py
python3 tools/python/font_modules.py list
python3 tools/python/font_modules.py validate
work=$(mktemp -d)
python3 -m venv "$work/base"
py="$work/base/bin/python"
"$py" -m pip install -r tools/python/requirements-font-processing.txt
"$py" -c 'import fontTools, pathops'
"$py" -m unittest discover -s tests/python -p 'test_*.py'
git diff --check
```

系统 FontForge 按需安装。非 PR 矩阵同时验证系统绑定和 CLI。直接运行 FontForge 的模组使用它自带的 Python 环境。

```bash
sudo apt-get update
sudo apt-get install -y fontforge python3-fontforge python3-venv
/usr/bin/python3 -c 'import fontforge; print(fontforge.version())'
printf '%s\n' 'import fontforge,sys' 'assert sys.argv[1:] == ["--input","a b","--output","out","--options-json","opts"]' > "$work/probe.py"
fontforge -lang=py -script "$work/probe.py" --input "a b" --output out --options-json opts
```

在同一终端继续。每个变体单独准备环境和输出，联网获取字体与许可。以下示例不会改写 module 目录。

```bash
for variant in cbdt colrv1; do
  dest="$work/$variant"
  env_dir="$dest/env"
  "$py" tools/python/font_modules.py plan --variant "$variant"
  "$py" tools/python/font_modules.py install --variant "$variant" --env-dir "$env_dir"
  "$py" tools/python/font_modules.py test --variant "$variant" --env-dir "$env_dir"
  "$py" tools/python/prepare_fonts.py --variant "$variant" --env-dir "$env_dir" \
    --font-dir "$dest/fonts" --licenses-output "$dest/licenses"
done
printf 'Results in %s\n' "$work"
```

打包时在干净副本中省略最后两个输出参数，使用默认的 `module/system/fonts/` 和 `module/META-INF/licenses/`。这些目录的无关文件会被清除，只能指定专用输出目录。完成 main.yml 中的安装器、module.prop、四个 ABI 工具、文档和许可证步骤后执行 `"$py" tools/python/validate_module.py --module module`，再打 ZIP 和执行 `unzip -t`。不要把构建目录、环境、原件副本或模组代码放进 module。

### 配置和扩展

`font-source/font-sources.toml` 顶层只写一次 `schema = 2`。schema 1 兼容旧的直通配置，使用 processors 必须升级。每个字体选择 all 或当前变体，只解析命中的描述。未绑定或 `processors = []` 时原字节直通，无需运行入口。local 的相对路径以仓库根目录为基准。所有命令可用 `--sources FILE` 指定来源文件，模组根为其同级的 `modules/`。list 显式扫描描述，validate 检查两个变体，plan 只显示所选计划。这三条命令都不联网或导入入口。

1. 自选匹配 `[a-z0-9][a-z0-9_-]{0,63}` 的 ID，新建 `font-source/modules/<id>/`。添加 README.md、run.py 和如下 module.toml。变更行为或依赖时提升三段数字版本。

```toml
schema = 1
id = "my-fix"
version = "1.0.0"
description = "修复单个字体的构建期问题"
runtime = "python"
entrypoint = "run.py"
timeout_seconds = 120
```

2. 入口在独立临时目录执行，用 `__file__` 找资源。只读输入副本，向不存在的输出路径写一个同容器的有效字体。三个参数都是绝对路径，options-json 是 UTF-8 JSON 文件。以下直通示例可用于验证接口。

```python
import argparse
import json
import shutil
from pathlib import Path

parser = argparse.ArgumentParser()
for key in ("--input", "--output", "--options-json"):
    parser.add_argument(key, required=True, type=Path)
args = parser.parse_args()
if json.loads(args.options_json.read_text(encoding="utf-8")) != {}:
    parser.error("no options supported")
shutil.copyfile(args.input, args.output)
```

3. 在目标 `[[fonts]]` 的所有字段之后、下一个字体之前添加绑定。可重复添加，按顺序将结果传入下一步。只允许 id 和可选 options，后者是 JSON 对象，默认空对象，不接受日期时间或非有限数值。具体选项由入口校验。命令、入口和环境配置不得写入字体绑定。

```toml
[[fonts.processors]]
id = "my-fix"
options = {}
```

4. 共享 Python 模组使用当前解释器。需要私有包时把固定依赖写在该目录的 requirements.txt。install 按选中 ID 去重，每次新建独立 venv，单次 pip 同时解析基础和私有清单。基础包版本冲突会失败。为每次构建使用新的临时 `--env-dir`，install、test、run 和 prepare 传同一路径，完成后可删除整份临时环境。直接使用 `runtime = "fontforge"` 时禁止私有 requirements.txt。如需两者，使用 Python 入口在 venv 中通过参数数组调用 `fontforge -lang=py -script` 子脚本。模组不得导入仓库工具、下载字体、写打包目录或清单。专属 unittest 放在模组的 tests/ 下，test 只对选中的 ID 各执行一次。

5. 在 install 后调试单个已绑定的模组。以下命令以当前绑定为例，输出留在临时目录。

```bash
id=fonttools-remove-overlaps
printf '{}\n' > "$work/options.json"
"$py" tools/python/font_modules.py run --id "$id" --input font-source/assets/UFSZeroExt.otf \
  --output "$work/out.otf" --options-json "$work/options.json" --env-dir "$work/cbdt/env"
```

停用时删除对应的 `[[fonts.processors]]` 和选项，保留 schema 2 和 assets 路径。最后一个引用移除后可删除整个模组目录。重跑上面的构建命令，用 `cmp font-source/assets/UFSZeroExt.otf "$work/cbdt/fonts/UFSZeroExt.otf"` 核实直通。完整撤销基础设施需要同时还原字体路径、配置、工具、测试和工作流。

### 信任边界和故障处理

只运行可信仓库代码。入口、辅助脚本、专属测试和安装依赖都能执行代码，临时目录和 venv 不提供安全沙箱。PR 仅做静态校验和离线夹具测试，不安装仓库模组的私有包，不执行其入口。禁止将凭据放进 URL、选项、输出或日志。子进程只继承必要的系统环境，不能依赖个人 pip 配置。

依赖准备失败先核对两份版本清单、解释器和环境目录。脚本错误按字体、变体、步骤号、ID、版本、退出码或超时定位。字体验证失败检查输出是否为非空普通文件，以及容器、轮廓、映射和度量能否读取。发布前校验会复核清单、许可和暂存字节。暂存失败保留上次成功结果。开始替换时先撤销旧清单，逐文件同盘替换，最后发布新清单。中途写盘失败可能留下混合文件，必须重新构建。任一命令非零退出即停止打包，不能凭旧清单判定成功。

## Rust

```bash
cargo fmt --all -- --check
cargo check --workspace --all-targets --locked
cargo test --workspace --all-targets --locked
cargo clippy --workspace --all-targets --locked -- -D warnings
```

## Shell / Repository

```bash
find module tests/shell -type f -name '*.sh' -print0 | xargs -0 -n1 bash -n

for test_script in tests/shell/*_test.sh; do bash "$test_script"; done
for test_script in tests/shell/*_test.sh; do busybox ash "$test_script"; done

python3 -m compileall -q tools/python
"$py" -m unittest discover -s tests/python -p 'test_*.py'
python3 tools/python/validate_repository.py
```

CI 构建后还会运行 `validate_module.py` 并生成 Unicode coverage 报告。Coverage 缺口只产生 warning；框架元数据、API、policy、许可证审核状态和打包资产不一致会按发布场景触发相应校验失败。

## 发布

1. 修改 `release.toml` 的 `framework_version` / `version_code` / Unicode 目标（如有需要）。
2. 确保 `font-source/font-sources.toml` 中所有公开分发字体的 `license` URL 已人工核对；Versioned Release 与 Nightly Release 都会拒绝带 `REVIEW_REQUIRED` 的 manifest。
3. 创建与 `release.toml` 完全一致的 tag，例如 `v2.0.0`。
4. CI 自动生成两个模块、update JSON、coverage report、font manifest 和 GitHub Release。

带 `-alpha/-beta/-rc` 的框架版本会自动创建 prerelease；这类模块默认不绑定 Stable `releases/latest` 更新通道。Nightly 使用 rolling `nightly` Release。
