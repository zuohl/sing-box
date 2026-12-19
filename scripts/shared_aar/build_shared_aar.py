#!/usr/bin/env python3
"""
build_shared_aar.py
为 sing-box 编译支持「JNI (VPN 模式) + CLI (Root 模式)」双模共享的 libbox.aar。
对主仓库代码零侵入，构建过程在临时 staging 目录中进行，后续同步上游无冲突。
"""

import argparse
import glob
import json
import os
import pathlib
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

ARCHES = {
    'arm64': ('arm64-v8a', 'aarch64-linux-android'),
    'arm': ('armeabi-v7a', 'armv7a-linux-androideabi'),
    '386': ('x86', 'i686-linux-android'),
    'amd64': ('x86_64', 'x86_64-linux-android'),
}

DEFAULT_TAGS = [
    "with_conntrack",
    "with_quic",
    "with_wireguard",
    "with_utls",
    "with_clash_api",
    "with_ebpf",
    "badlinkname",
    "tfogo_checklinkname0",
]

# The workflows install kotlinc at this version; sing-ffi compiles the generated
# Kotlin bindings with it.
KOTLIN_VERSION = "2.4.10"


def run_cmd(command, cwd=None, env=None, log_file=None):
    cmd_str = ' '.join(str(c) for c in command)
    print(f'+ {cmd_str}', flush=True)
    if log_file:
        with open(log_file, 'w', encoding='utf-8') as out:
            res = subprocess.run(command, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT)
        with open(log_file, 'r', encoding='utf-8', errors='replace') as out:
            output = out.read()
        if res.returncode != 0:
            raise RuntimeError(f"Command failed (exit code {res.returncode}):\n{output}")
        return output.strip()
    res = subprocess.run(command, cwd=cwd, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if res.returncode != 0:
        raise RuntimeError(f"Command failed (exit code {res.returncode}):\n{res.stdout}")
    return res.stdout.strip()


def resolve_ndk():
    ndk_home = os.environ.get('ANDROID_NDK_HOME') or os.environ.get('ANDROID_NDK_ROOT')
    if ndk_home and os.path.isdir(ndk_home):
        return pathlib.Path(ndk_home)
    android_home = os.environ.get('ANDROID_HOME') or os.environ.get('ANDROID_SDK_ROOT')
    if android_home:
        candidates = sorted(glob.glob(os.path.join(android_home, 'ndk', '*')), reverse=True)
        if candidates and os.path.isdir(candidates[0]):
            return pathlib.Path(candidates[0])
    # Fallback to macOS default location
    default_mac = os.path.expanduser('~/Library/Android/sdk/ndk')
    if os.path.isdir(default_mac):
        candidates = sorted(glob.glob(os.path.join(default_mac, '*')), reverse=True)
        if candidates and os.path.isdir(candidates[0]):
            return pathlib.Path(candidates[0])
    raise RuntimeError("Cannot find Android NDK. Please set ANDROID_NDK_HOME environment variable.")


def resolve_clang(ndk_dir):
    sys_name = platform.system()
    host_map = {'Darwin': 'darwin-x86_64', 'Linux': 'linux-x86_64', 'Windows': 'windows-x86_64'}
    host = host_map.get(sys_name, 'linux-x86_64')
    suffix = '.exe' if sys_name == 'Windows' else ''
    clang = ndk_dir / 'toolchains' / 'llvm' / 'prebuilt' / host / 'bin' / ('clang' + suffix)
    if not clang.is_file():
        # Try finding any clang under llvm/prebuilt
        any_clang = list(ndk_dir.glob('toolchains/llvm/prebuilt/*/bin/clang' + suffix))
        if any_clang and any_clang[0].is_file():
            return any_clang[0]
        raise RuntimeError(f"Cannot find clang in NDK: {clang}")
    return clang


def get_version(repo_dir):
    try:
        ver = run_cmd(['git', 'describe', '--tags', '--always'], cwd=repo_dir)
        return ver.strip().lstrip('v')
    except Exception:
        return '1.15.0'


def prepare_staging_sources(repo_dir, stage_dir):
    """
    在 staging 目录中临时准备带有 CLI 转换的源码，保持主仓库 100% 干净
    """
    source_dir = stage_dir / 'sing-box'
    # 拷贝核心工程，跳过 .git 和大文件
    def ignore_patterns(path, names):
        ignored = set()
        if '.git' in names:
            ignored.add('.git')
        if 'bin' in names:
            ignored.add('bin')
        return ignored

    shutil.copytree(repo_dir, source_dir, ignore=ignore_patterns, symlinks=True)

    # 1. 复制 environment 模块到 common/androidcli
    target_env = source_dir / 'common' / 'androidcli'
    target_env.parent.mkdir(parents=True, exist_ok=True)
    scripts_env = repo_dir / 'scripts' / 'shared_aar' / 'environment'
    shutil.copytree(scripts_env, target_env)

    # 2. 改造 cmd/sing-box/*.go，使其成为库包 androidcli 并导出 Run()
    cmd_dir = source_dir / 'cmd' / 'sing-box'
    env_pkg = 'github.com/sagernet/sing-box/common/androidcli'
    # The whole directory becomes one library package; its tests cannot follow.
    for go_file in cmd_dir.glob('*_test.go'):
        go_file.unlink()
    for go_file in cmd_dir.glob('*.go'):
        if go_file.name.endswith('_test.go'):
            continue
        text = go_file.read_text(encoding='utf-8')
        text = text.replace('package main', 'package androidcli', 1)
        if go_file.name == 'main.go':
            text = text.replace('func main()', 'func Run()', 1)
        if 'func init() {' in text:
            text = text.replace('func init() {', 'func init() {\n\tif !environment.IsCLI { return }', 1)
            text = text.replace('package androidcli', f'package androidcli\n\nimport environment "{env_pkg}"', 1)
        go_file.write_text(text, encoding='utf-8')

    # 3. 为所有读取 os.Getenv 的包注入环境变量初始化
    for go_file in source_dir.rglob('*.go'):
        if go_file.name.endswith('_test.go') or go_file.is_relative_to(target_env):
            continue
        text = go_file.read_text(encoding='utf-8')
        if re.search(r'os\.(?:Getenv|LookupEnv)\(', text) and env_pkg not in text:
            text, count = re.subn(r'(?m)^(package \w+)\s*$', rf'\1\n\nimport _ "{env_pkg}"', text, count=1)
            if count == 1:
                go_file.write_text(text, encoding='utf-8')

    # 4. Android ROOT CLI system DNS observer (ported from AndroidLibBoxLite)
    systemdns_src = repo_dir / 'native' / 'systemdns'
    if systemdns_src.is_dir():
        shutil.copytree(
            systemdns_src, target_env / 'systemdns',
            ignore=shutil.ignore_patterns('*_test.go', 'java'),
        )
    source_managed = (
        repo_dir / 'scripts' / 'shared_aar' / 'patches' / 'dns_systemconfig' / 'source_managed.go.txt'
    )
    if source_managed.is_file():
        systemconfig_dir = source_dir / 'dns' / 'transport' / 'local' / 'systemconfig'
        shutil.copyfile(source_managed, systemconfig_dir / 'source_managed.go')
        resolv = systemconfig_dir / 'source_resolv.go'
        text = resolv.read_text(encoding='utf-8')
        target = 'func (s *Source) Configuration() *Config {\n'
        replacement = (
            'func (s *Source) Configuration() *Config {\n'
            '\tif config := managedConfiguration(); config != nil {\n'
            '\t\treturn config\n'
            '\t}\n'
        )
        if target not in text:
            raise RuntimeError('managed system DNS hook not found in source_resolv.go')
        resolv.write_text(text.replace(target, replacement, 1), encoding='utf-8')

    # 5. Start the system DNS observer only for a running CLI service, after the
    # run loop's signal handler exists so a helper failure shuts down gracefully.
    cmd_run = cmd_dir / 'cmd_run.go'
    if cmd_run.is_file() and (target_env / 'systemdns').is_dir():
        text = cmd_run.read_text(encoding='utf-8')
        adapter_import = '\t"github.com/sagernet/sing-box/adapter"\n'
        if adapter_import not in text:
            raise RuntimeError('adapter import not found in cmd_run.go')
        text = text.replace(
            adapter_import,
            adapter_import + '\tandroidsystemdns "github.com/sagernet/sing-box/common/androidcli/systemdns"\n',
            1,
        )
        signal_hook = '\tdefer signal.Stop(osSignals)\n\tfor {\n'
        if signal_hook not in text:
            raise RuntimeError('signal handler not found in cmd_run.go')
        text = text.replace(
            signal_hook,
            '\tdefer signal.Stop(osSignals)\n'
            '\tif androidsystemdns.RequiresSystemDNS(options) {\n'
            '\t\tdefer androidsystemdns.StartService(".")()\n'
            '\t}\n'
            '\tfor {\n',
            1,
        )
        cmd_run.write_text(text, encoding='utf-8')

    return source_dir


def build_system_dns_helper(repo_dir, source_dir, work_dir, env):
    """
    用 javac + D8 生成 system-dns-helper.dex，供 go:embed 打进 libbox.so。
    """
    sdk = env.get('ANDROID_HOME') or env.get('ANDROID_SDK_ROOT')
    if not sdk or not os.path.isdir(sdk):
        raise RuntimeError('ANDROID_HOME/ANDROID_SDK_ROOT is required to build the system DNS helper')
    sdk = pathlib.Path(sdk).resolve()

    def highest(pattern):
        candidates = glob.glob(str(sdk / pattern))
        if not candidates:
            return None
        # Sort by numeric version components, not lexicographically.
        return pathlib.Path(max(candidates, key=lambda p: tuple(int(x) for x in re.findall(r'\d+', p))))

    android_jar = highest('platforms/android-*/android.jar')
    d8_jar = highest('build-tools/*/lib/d8.jar')
    for required in (android_jar, d8_jar):
        if required is None or not required.is_file():
            raise RuntimeError(f'Android SDK component missing for system DNS helper: {required}')

    suffix = '.exe' if os.name == 'nt' else ''
    java_home = env.get('JAVA_HOME')

    def java_tool(name):
        return str(pathlib.Path(java_home) / 'bin' / (name + suffix)) if java_home else name + suffix

    classes = work_dir / 'system-dns-classes'
    dex = work_dir / 'system-dns-dex'
    classes.mkdir(parents=True, exist_ok=True)
    dex.mkdir(parents=True, exist_ok=True)
    sources = sorted((repo_dir / 'native' / 'systemdns' / 'java').rglob('*.java'))
    if not sources:
        raise RuntimeError('system DNS helper Java sources are missing')
    run_cmd([
        java_tool('javac'), '--release', '8', '-classpath', str(android_jar),
        '-d', str(classes), *map(str, sources),
    ], cwd=repo_dir, env=env)
    run_cmd([
        java_tool('java'), '-cp', str(d8_jar), 'com.android.tools.r8.D8', '--release',
        '--min-api', '26', '--lib', str(android_jar), '--output', str(dex),
        *map(str, sorted(classes.rglob('*.class'))),
    ], cwd=repo_dir, env=env)
    if sorted(path.name for path in dex.iterdir()) != ['classes.dex']:
        raise RuntimeError('System DNS helper must fit in one dex')
    target = source_dir / 'common' / 'androidcli' / 'systemdns' / 'helper.dex'
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(dex / 'classes.dex', target)


def package_aar(baseline_aar, target_aar, launchers):
    """
    sing-ffi 生成的 baseline AAR 已包含带 JNI + CLI 导出的 libbox.so，
    这里只追加微型启动器 libsing-box.so。
    """
    expected = {f'jni/{abi}/libbox.so' for abi in launchers}
    with zipfile.ZipFile(baseline_aar, 'r') as original, zipfile.ZipFile(target_aar, 'w', zipfile.ZIP_DEFLATED) as out:
        actual = {name for name in original.namelist() if name.startswith('jni/') and name.endswith('.so')}
        if actual != expected:
            raise RuntimeError(f'Unexpected sing-ffi native entries: {actual}')
        for entry in original.infolist():
            if entry.filename in expected:
                entry.external_attr = (stat.S_IFREG | 0o755) << 16
            out.writestr(entry, original.read(entry))
        for abi, path in launchers.items():
            entry = zipfile.ZipInfo(f'jni/{abi}/libsing-box.so')
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = (stat.S_IFREG | 0o755) << 16
            out.writestr(entry, path.read_bytes())


def prepare_ffi(source_dir, stage_dir, env):
    """Stage a writable sing-ffi checkout; Windows needs its kotlinc invocation fixed."""
    module = 'github.com/sagernet/sing-ffi'
    info = json.loads(run_cmd(['go', 'mod', 'download', '-json', module], cwd=source_dir, env=env))
    staged = stage_dir / 'sing-ffi'
    shutil.copytree(info['Dir'], staged, copy_function=shutil.copyfile)
    builder = staged / 'internal' / 'android' / 'build.go'
    text = builder.read_text(encoding='utf-8')
    if os.name == 'nt':
        old = 'compile := exec.CommandContext(ctx, "kotlinc", append(args, source)...)'
        new = (
            'jar, err := jvm.CoroutinesJar()\n'
            '\t\t\tif err != nil {\n'
            '\t\t\t\treturn err\n'
            '\t\t\t}\n'
            '\t\t\tcompiler := filepath.Join(filepath.Dir(jar), "kotlin-compiler.jar")\n'
            '\t\t\tflags := []string{"-XX:ActiveProcessorCount="+procs, "-cp", compiler, "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler"}\n'
            '\t\t\tvar compilerArgs []string\n'
            '\t\t\tfor _, arg := range args {\n'
            '\t\t\t\tif strings.HasPrefix(arg, "-J") {\n'
            '\t\t\t\t\tflags = append(flags, strings.TrimPrefix(arg, "-J"))\n'
            '\t\t\t\t} else {\n'
            '\t\t\t\t\tcompilerArgs = append(compilerArgs, arg)\n'
            '\t\t\t\t}\n'
            '\t\t\t}\n'
            '\t\t\tcompile := exec.CommandContext(ctx, "java", append(append(flags, compilerArgs...), source)...)'
        )
        if old not in text:
            raise RuntimeError('sing-ffi kotlinc invocation not found')
        text = text.replace(old, new, 1)
        builder.write_text(text, encoding='utf-8')
    run_cmd(['go', 'mod', 'edit', f'-replace={module}={staged}'], cwd=source_dir, env=env)
    return info['Version']


def configure_ffi_manifest(source_dir, stage_dir, args):
    manifest = source_dir / 'experimental' / 'libbox' / 'ffi.json'
    config = json.loads(manifest.read_text(encoding='utf-8'))
    config['exclude'].append('AndroidBoxCLI_v1')
    config['build']['tags'] = list(args.tags)
    android = [p for p in config['platforms'] if p.get('id') == 'android-main']
    if not android:
        raise RuntimeError('android-main platform missing from ffi.json')
    android[0].update(
        min_sdk=args.api,
        targets=list(args.arch),
        ndk_version='',
        output=(stage_dir / 'baseline.aar').as_posix(),
    )
    manifest.write_text(json.dumps(config, indent=2), encoding='utf-8')
    return manifest


def build(args):
    repo_dir = pathlib.Path(__file__).resolve().parents[2]
    ndk_dir = resolve_ndk()
    clang = resolve_clang(ndk_dir)
    version = get_version(repo_dir)

    print(f"=== 构建双模共享 libbox.aar ===")
    print(f"仓库: {repo_dir}")
    print(f"版本: {version}")
    print(f"NDK: {ndk_dir}")
    print(f"Clang: {clang}")
    print(f"目标架构: {args.arch}")

    work_dir = pathlib.Path(args.work_dir).resolve() if args.work_dir else pathlib.Path(tempfile.mkdtemp(prefix='libbox-shared-'))
    work_dir.mkdir(parents=True, exist_ok=True)

    try:
        stage_dir = work_dir / 'staging'
        stage_dir.mkdir(parents=True, exist_ok=True)

        source_dir = prepare_staging_sources(repo_dir, stage_dir)
        build_system_dns_helper(repo_dir, source_dir, stage_dir, os.environ.copy())

        # 环境变量与构建参数
        env = os.environ.copy()
        for name in ('GOOS', 'GOARCH', 'GOARM', 'CC', 'CXX', 'CGO_ENABLED'):
            env.pop(name, None)
        env['CGO_ENABLED'] = '1'
        env['CGO_LDFLAGS'] = '-Wl,-z,max-page-size=16384'
        # Cronet's exact archive name is rejected by Go's cgo flag filter.
        env['CGO_LDFLAGS_ALLOW'] = r'-l:libcronet\.a'

        shared_assets_dir = repo_dir / 'scripts' / 'shared_aar'

        # CLI 入口与 JNI 绑定打进同一个 libbox.so
        shutil.copyfile(
            shared_assets_dir / 'cli_export.go',
            source_dir / 'experimental' / 'libbox' / 'cli_export_android.go',
        )
        prepare_ffi(source_dir, stage_dir, env)
        manifest = configure_ffi_manifest(source_dir, stage_dir, args)

        print("正在执行 sing-ffi build 生成基础 AAR...")
        run_cmd([
            'go', 'tool', 'sing-ffi', 'build', str(manifest),
            '--platform', 'android-main',
            '--set', f'VERSION={version}',
        ], cwd=source_dir, env=env, log_file=work_dir / 'sing-ffi.log')

        baseline_aar = stage_dir / 'baseline.aar'
        if not baseline_aar.is_file():
            raise RuntimeError(f'sing-ffi did not produce {baseline_aar}')

        # 第二阶段：逐个架构编译微型启动器 libsing-box.so
        launchers = {}
        jni_dir = stage_dir / 'jni'

        for arch in args.arch:
            abi, triple = ARCHES[arch]
            out_abi_dir = jni_dir / abi
            out_abi_dir.mkdir(parents=True, exist_ok=True)
            target_flag = f'--target={triple}{args.api}'

            print(f"正在编译 {abi} 的微型启动器 libsing-box.so...")
            launcher_so = out_abi_dir / 'libsing-box.so'
            common = [
                str(clang), target_flag,
                '-O2', '-fPIC',
                '-Wl,-z,max-page-size=16384',
                '-Wl,--build-id=none', '-Wl,-s',
            ]
            run_cmd(common + [
                '-fPIE', '-pie',
                '-Wall', '-Wextra', '-Werror',
                '-o', str(launcher_so),
                str(shared_assets_dir / 'launcher.c'),
                '-ldl',
            ], cwd=source_dir, env=env)

            launchers[abi] = launcher_so

        # 第三阶段：组装最终 AAR
        out_aar = pathlib.Path(args.output).resolve()
        out_aar.parent.mkdir(parents=True, exist_ok=True)
        print(f"正在组装 AAR 产物: {out_aar}")
        package_aar(baseline_aar, out_aar, launchers)

        print(f"=== 构建成功: {out_aar} ({out_aar.stat().st_size / 1024 / 1024:.2f} MB) ===")

    finally:
        if not args.work_dir and work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--arch', nargs='+', choices=list(ARCHES.keys()), default=['arm64'])
    parser.add_argument('--api', type=int, default=24)
    parser.add_argument('--tags', nargs='+', default=DEFAULT_TAGS)
    parser.add_argument('--output', default='libbox.aar')
    parser.add_argument('--work-dir', help='保留编译过程的中间文件和日志')
    args = parser.parse_args()
    build(args)


if __name__ == '__main__':
    main()
