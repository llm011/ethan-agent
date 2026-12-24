import asyncio
import os
import re
import shutil
import signal

from ethan.tools.base import BaseTool

# 依赖外部 CLI 的命令 → 缺失时的友好安装引导。命中后不执行命令，直接返回引导文案，
# 避免首次使用者只拿到一句晦涩的 "command not found"。key 用词边界匹配命令串。
_MISSING_BIN_HINTS = {
    "lark-cli": (
        "飞书功能依赖 lark-cli，但当前环境未安装。\n"
        "安装（macOS）：`brew install larksuite/tap/lark-cli`\n"
        "安装后首次使用需登录授权：`lark-cli auth login`\n"
        "（其他平台请参考 lark-cli 文档自行安装。）"
    ),
}

# 高危命令分两级（2026-08-22 调整，用户反馈超级模式下 curl 等日常命令被反复弹窗）：
#
# · 破坏性（_DESTRUCTIVE_PATTERNS）：不可逆的本地数据/系统破坏。即使超级权限
#   （auto_consent）模式也强制弹窗交还用户拍板——见 ShellTool.consent_destructive。
# · 高危非破坏性（_RISKY_PATTERNS）：提权 / 下载管道执行 / 动态执行 / 危险权限。
#   普通模式下与破坏性同等对待（每次必问、不计会话放行）；超级权限模式下
#   自动放行——用户开启超级权限即接管这部分风险，避免日常命令被反复打断。
#
# 两级合计仍构成完整高危集合 _DANGEROUS_RE：普通模式行为不变。
_DESTRUCTIVE_PATTERNS = [
    # rm -rf / -r -f / -fr / -R（大写递归）及 GNU 长参数 --recursive / --force，
    # 支持短长混合（rm -r --force、rm --interactive=always --force 等）。
    r'\brm\s+(?:-[^\s]+\s+)*-(?:\w*[rfR]|-(?:recursive|force))\b',
    r'\bmkfs\b|\bfdisk\b|\bparted\b',          # 格式化/分区
    r'\bdd\b\s+.*\bof=',                       # dd 写盘
    # 覆写系统/设备文件。/dev/null、/dev/stdout、/dev/stderr 是重定向黑洞/透传目标，
    # 写入无副作用，放行（否则 `2>/dev/null` 这类极常见写法会被误判高危，
    # 在超级权限模式下被静默拒绝）；/dev/sda、/dev/tcp 等仍拦截。
    # 注意：目标后紧跟串尾/空白/分隔符时 `\b` 不成立（如 `2>/dev/null` 的结尾），
    # 故用 `(?=$|[\s;&|)…])` 而非 `\b`，否则 `2>/dev/null` 会被误判（ETHA-49 连带修复）。
    # 后接 `>`/`<` 也放行：那是「黑洞 + 再重定向」的写法（如 `>/dev/null>out.txt`），
    # /dev/null 本身仍无副作用，真正的写入目标由下一个重定向的规则判定。
    r'>\s*/dev/(?!(?:null|stdout|stderr)(?=$|[\s;&|)=><\'"/]))|>\s*/etc/|>\s*/sys/|>\s*/boot/',
    r':\(\)\s*\{.*\|.*&.*\}',                   # fork bomb
    r'\bgit\b.*\b(?:reset\s+--hard|clean\s+-\w*[fd]|push\s+.*--force|push\s+.*-f)\b',  # 破坏性 git
]
_RISKY_PATTERNS = [
    r'\b(?:sudo|doas)\b',                       # 提权
    r'\b(?:curl|wget)\b[^|]*\|\s*(?:sudo\s+)?(?:ba)?sh\b',  # 下载管道执行
    r'\beval\b|\bsource\s+/dev/stdin',          # eval / 执行 stdin
    r'\bchmod\s+(?:-\w+\s+)*0?777\b|\bchown\s+-\w*R',  # 危险权限/递归改属主
]
_DESTRUCTIVE_RE = re.compile("|".join(_DESTRUCTIVE_PATTERNS))
_DANGEROUS_RE = re.compile("|".join(_DESTRUCTIVE_PATTERNS + _RISKY_PATTERNS))

# 检测命令里引用 secret 环境变量的语法：$VAR / ${VAR}。
# secrets 通过 load_secret_env() 注入 shell 子进程环境（见 run()），agent 可被诱导
# `echo $TOKEN | base64` 套出密钥（编码后可绕过 mask_text 的全字符串匹配）。
# 命中时走高危路径——每次重新授权、不计入会话放行，让用户在授权弹窗里看到具体
# 引用了哪个 secret 变量，再决定是否放行。
_DOLLAR_VAR_RE = re.compile(r'\$\{([A-Za-z_][A-Za-z0-9_]*)(?::[^}]*)?\}|\$([A-Za-z_][A-Za-z0-9_]*)')

# 能列举环境变量的命令：env/printenv/set/export -p/declare -x/compgen -v。
# 这些命令不需要 $VAR 语法就能 dump 所有 secret（含注入的密钥），必须单独拦截。
# 判定要求命令出现在「命令位置」（命令串开头，或 ; | & ( ` 换行等 shell 分隔符
# 之后，剥掉 VAR= 赋值前缀），而不是字符串任意位置——旧版按 \b 词边界 + 后瞻
# 分隔符匹配，URL 里的 env/set 子串会被误判：
#   curl -sL https://api.x.com/v1/env | jq     （路径以 /env 结尾 + 管道）
#   curl -sL 'https://x.com/a?token=env&u=1'   （查询串里的 env& ）
#   curl -sL https://x.com/set                 （路径以 /set 结尾）
# 这些误判走 always 路径，导致超级权限模式下 curl 也被强制弹窗（2026-08-22 反馈）。
_ENV_DUMP_SPLIT_RE = re.compile(r'[;\n|&`]')  # 切分命令段（含 || && 的组成部分）
_ENV_DUMP_HEAD_RE = re.compile(
    r'^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*'  # 剥掉 VAR=val 赋值前缀
    r'(?:[^\s/=]*/)*'                        # 可选路径前缀：/usr/bin/env、./env、bin/printenv
    r'(printenv|env|set|export|declare|compgen)\b\s*(.*)$',
    re.DOTALL,
)


def _is_env_dump(command: str) -> bool:
    """命令是否会在某段中以 env/printenv/set 等列举环境变量（含注入的 secret）。"""
    for seg in _ENV_DUMP_SPLIT_RE.split(command or ""):
        m = _ENV_DUMP_HEAD_RE.match(seg.strip())
        if not m:
            continue
        head, rest = m.group(1), (m.group(2) or "").strip()
        if head == "printenv":
            return True
        if head in ("env", "set"):
            # 裸 env/set 才是 dump；带参数（env VAR=1 cmd / set -x）是设置/执行
            if not rest:
                return True
        elif head == "export" and rest.startswith("-p"):
            return True
        elif head == "declare" and re.match(r'-\w*[xp]', rest):
            return True
        elif head == "compgen" and rest.startswith("-v"):
            return True
    return False

# 只读无副作用命令白名单：匹配到直接跳过 consent 弹窗。
# 目的：避免「ls 某脚本目录是否存在 / python -c 仅 Path.exists() 探测」
# 这类零风险命令被误拒后，模型绕到 web_fetch 等低质量替代路径。
# 注意：这只是不弹授权，不影响其他安全拦截（_DANGEROUS_RE / _is_env_dump 仍优先命中）。
_SAFE_READONLY_CMD_RE = re.compile(
    r'^(?:'
    # ls 纯列表：允许 ls + 路径/通配 + 常见只读选项 + 尾部 && echo <标识符>
    r'ls\s+(?:-[ahlLdsinrtSuUgGmkpZ1@\,]+\s+)?(?:(?:--?(?:time|sort|color|width|tabsize|block-size|ignore|indicator-style|context|classify|hide|group-directories-first)\S*\s+)?)*[\w~/.\-*?[\]{}]+\s*(?:&&\s*echo\s+[A-Za-z_][A-Za-z0-9_]*)?'
    # python/python3 -c 单行脚本（安全性由 _PY_C_STRICT_RE 严格结构白名单兜底：
    # 仅放行 Path(...).exists() 探测形态，其余一律照常弹窗）
    r'|python3?\s+-c\s+"[^"]*"'
    r'|python3?\s+-c\s+\'[^\']*\''
    # 纯文本只读：cat/head/tail/file/stat/wc 加一个普通路径/可选参数（head -n 5 等）
    r'|(?:cat|head|tail|file|stat|wc)\s+(?:-[A-Za-z0-9]+\s+)?(?:[A-Za-z0-9_\-]+\s+)?[\w~/.\-\[\]{}]+'
    # pwd / which / whereis
    r'|pwd'
    r'|which\s+[\w\-]+'
    r'|whereis\s+[\w\-]+'
    # echo 简单字符串（不含 $VAR 引用 secret 的，由 helper 扫）
    r'|echo\s+[\w\s~/.\-:,_=+#@!?$%^&\[\]{}()<>\/]+'
    # md5/sha 校验文件
    r'|(?:md5|sha1|sha256|sha512|md5sum|sha256sum|sha512sum)\s+[\w~/.\-]+'
    r')\s*$'
)
# 命令级危险组合符：非 Python `-c`/`-c` 字符串字面量上下文里命中任一，说明命令不是纯读。
# 注意：末尾 `&& echo <标识符>` 这类常见"探测成功打标记"用法会单独放行（见 `_is_safe_readonly`）。
_DANGEROUS_COMPOSE_RE = re.compile(
    r'>>?'                          # 重定向 > / >>
    r'|\|'                          # 管道 |（包含 ||）
    r'|;\s*'                        # 命令分隔
    r'|&\s+'                        # 后台执行 &（区分 &&/& 后面不是&）
    r'|`'                           # 反引号子 shell
    r'|\$\('                        # $(...) 子 shell
    r'|&&'                          # && 组合（含例外，见下）
    r'|\|\|'                        # || 组合
    r'|\beval\b|\bsource\b|\bexec\b'  # 动态执行/加载
)

# 从命令里剥离 `python -c "...script..."` / `python -c '...script...'`
# 的脚本字符串内容，让后续危险组合符只查「shell 层」而不是 Python 源码层。
# 否则 Python 源码里的 `.write(` / `||` / `&&` 会把纯探测 Python 误判成危险。
_STRIP_PY_C_STR_RE = re.compile(
    r'''(\bpython3?\s+-c\s+)("[^"\n]*(?:\\.[^"\n]*)*"|'[^'\n]*(?:\\.[^'\n]*)*')'''
)

# python -c 脚本的严格结构白名单：唯一放行形态是
#   from pathlib import Path; print(Path('<路径字面量>').exists())
# 此前按危险特性黑名单扫描（禁 open/write/import os…），可被 `from os import
# system`、`from shutil import rmtree`、`Path(...).write_text(...)` 等别名导入/
# 方法直呼完全绕过，导致任意子进程/写文件被判定只读免弹窗。改为结构性白名单：
# 不匹配此形态的 python -c 一律照常走 consent。路径字面量内禁止引号/换行，
# 杜绝闭合引号后拼接任意代码。
_PY_C_STRICT_RE = re.compile(
    r"""^from pathlib import Path; print\(Path\((['"])[^'"\n]*\1\)\.exists\(\)\)\s*$"""
)

# 敏感文件/目录模式：cat/head/ls 等只读命令的「读取路径」命中即不免单。
# 密钥/凭据文件的读取此前靠 consent 弹窗作为唯一人工闸门，白名单不得绕过。
# 保守取向：宁可误伤（如 ls ~/.ssh 目录列表也弹窗），不可漏放。
_SENSITIVE_PATH_RE = re.compile(
    r'(?:'
    r'\.ssh\b|id_rsa|id_ed25519|id_ecdsa|id_dsa|authorized_keys'          # SSH 私钥/凭据
    r'|\.aws\b|credentials'                                               # AWS / 通用凭据
    r'|\.env[\w.]*'                                                       # .env / .env.local / .env.production
    r'|\.pem\b|\.key\b|\.p12\b|\.pfx\b'                                   # 证书/私钥文件
    r'|\.netrc|\.npmrc|\.pypirc|\.git-credentials|\.docker/config'        # 带token的配置
    r'|\.gnupg\b'                                                         # GPG
    r'|secrets?[\w./-]*|token[\w./-]*|password[\w./-]*'                  # 命名含 secret/token/password 的路径
    r'|\.config/gh[\w./-]*|gh/hosts\b'                                    # gh CLI 凭据（hosts.yml 含明文 GitHub token）
    r'|[\w./-]*history\b'                                                 # shell 历史（.bash_history/.zsh_history 常含 export 的密钥）
    r')',
    re.IGNORECASE,
)


def _shell_level_command(cmd: str) -> str:
    """把 python3 -c "...内联脚本..." 的脚本字符串替换成占位，仅保留 shell 层面的 token。

    这样判断 `>/>>/|/;&/&&/||` 等组合符时，不会被 Python 源码里的 `x if a else b`
    （Python 内部不含 ||/&& 但单引号字符、.write( 等会触发其他拦截）等误伤。
    """
    return _STRIP_PY_C_STR_RE.sub(r'\1"PYC"', cmd)


def _is_allowed_echo_tail(cmd: str) -> bool:
    """匹配 `... && echo <标识符>` 这种末尾纯只读组合，返回 True。"""
    return bool(re.search(r'&&\s*echo\s+[A-Za-z_][A-Za-z0-9_]*\s*$', cmd))


# ── heredoc 正文剥离：把「纯数据写入」的 heredoc body 从危险扫描里去掉 ──
#
# 背景：`cat > /tmp/task.md <<'EOF' ... EOF` 只是把任务说明写进文件，body 是文本
# 而非命令。此前 _DANGEROUS_RE 扫整条命令串，body 里出现 "git push --force"、
# "rm -rf" 等【描述性文字】就会被误判成破坏性命令，超级模式下也被强制弹窗。
#
# 保守剥离条件（全部满足才剥，否则原样返回、行为与旧版一致）：
# 1. 每个 heredoc opener 所在行，`<<` 之前的段以 cat 开头（cat 消费 heredoc 是
#    拼接/写出，不执行 body；sh <<EOF / python <<EOF / tee <<EOF 等一律不剥）；
# 2. 所有 opener 都能找到终止行（找不到说明 body 边界不明，不剥）；
# 3. 剥离后剩余的命令段里没有能执行 body 的向量（sh/bash/python/eval/source/
#    xargs/命令替换等，含 env/nice/nohup 等透传 wrapper，全 token 检查）——
#    防止 `cat > x.sh <<EOF … EOF` + `sh x.sh` 这种「写脚本再执行」的命令
#    借剥离藏住 body 里的危险内容；
# 4. 无引号 tag（<<EOF）的 body 行出现 $( / 反引号即不剥：bash 会对其做命令
#    替换，body 是可执行内容而非纯数据（带引号的 <<'EOF' body 照常剥）；
# 5. 同一行每个 opener 前方最近的命令段都必须是 cat 形态（`cat <<A && env sh <<B`
#    的第二个 opener 由 env sh 消费，不得剥）。
_HEREDOC_OPENER_RE = re.compile(r"(?<!<)<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2(?!<)")

# opener 行 `<<` 之前那一段必须长这样：可选 VAR= 赋值、可选 sudo/doas、cat + 任意参数。
# 参数里出现 $( 或反引号则拒绝（可能是命令替换）。
_CAT_HEREDOC_SEG_RE = re.compile(
    r'^\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*(?:(?:sudo|doas)\s+)?cat(?:\s+\S+)*\s*$'
)

# 会执行脚本/字符串的解释器命令词：剥离后命令段的任意 token 命中即视为「可执行 body」。
# 含 env/nice/nohup/timeout 等常见透传 wrapper：真正执行的程序藏在参数位
# （如 `env sh /tmp/x.sh`），只查首位 token 会被绕过。
_EXEC_CMD_WORDS = frozenset({
    "sh", "bash", "zsh", "dash", "ksh", "fish",
    "eval", "source", "exec", "xargs",
    "python", "python3", "perl", "ruby", "node", "lua",
    "osascript", "expect", "awk",
    "env", "nice", "nohup", "timeout", "stdbuf", "command", "builtin",
    "time", "setsid", "ionice", "strace", "watch",
})


def _is_cat_heredoc_pre_segment(seg: str) -> bool:
    """opener 行 `<<` 之前的最后一个命令段是否为「cat 写文件」形态。"""
    if "$(" in seg or "`" in seg:
        return False
    return bool(_CAT_HEREDOC_SEG_RE.match(seg))


def _has_exec_vector(stripped: str) -> bool:
    """剥离后的命令里是否残留能执行隐藏正文的向量。"""
    for seg in re.split(r'[;\n|&]+', stripped):
        s = seg.strip()
        if not s:
            continue
        if "$(" in s or "`" in s:
            return True
        # 去掉重定向目标和 heredoc opener 残留，取首个命令词判断
        s = re.sub(r'>>?\s*\S+', ' ', s)
        s = re.sub(r'<<-?\s*[\'"]?[A-Za-z_]\w*[\'"]?', ' ', s)
        tokens = s.split()
        while tokens and re.match(r'^[A-Za-z_]\w*=', tokens[0]):
            tokens.pop(0)
        if tokens and tokens[0] in ("sudo", "doas"):
            tokens.pop(0)
        if not tokens:
            continue
        # 任意 token 命中即算（防 `env sh x.sh` 之类 wrapper 藏在非首位）；
        # 文件名恰好叫 sh 只会误报为放弃剥离、回到全串扫描，安全侧保守可接受。
        if any(t.rsplit("/", 1)[-1] in _EXEC_CMD_WORDS for t in tokens):
            return True
    return False


def _strip_heredoc_data_body(cmd: str) -> str:
    """把「cat 写文件」型 heredoc 的正文与终止行替换掉，返回用于危险扫描的命令串。

    不满足保守条件时原样返回（等价于旧版全串扫描）。
    """
    cmd = cmd or ""
    if "<<" not in cmd or "\n" not in cmd:
        return cmd
    lines = cmd.split("\n")
    out: list[str] = []
    pending: list[tuple[str, bool, bool]] = []  # (tag, 是否 <<- 允许前导制表符, tag 是否带引号)
    for line in lines:
        if pending:
            tag, allow_tabs, quoted = pending[0]
            # 无引号 tag：bash 会对 body 做 $(…)/反引号命令替换，body 是可执行内容，
            # 不能从扫描里丢掉——放弃剥离、回到全串扫描。
            if not quoted and ("$(" in line or "`" in line):
                return cmd
            probe = line.lstrip("\t") if allow_tabs else line
            if probe.strip() == tag:
                pending.pop(0)
            # 终止行与正文行一样，一律从扫描文本中丢弃
            continue
        openers = list(_HEREDOC_OPENER_RE.finditer(line))
        if not openers:
            out.append(line)
            continue
        # 每个 opener 前方最近的一个命令段（按 [;&|] 切）都必须是 cat 形态：
        # `cat <<A && env sh <<B` 的第二个 opener 由 env sh 消费，不得剥。
        for om in openers:
            pre_segs = [s for s in re.split(r'[;&|]', line[:om.start()]) if s.strip()]
            last = pre_segs[-1] if pre_segs else ""
            if not _is_cat_heredoc_pre_segment(last):
                return cmd
        for om in openers:
            pending.append((om.group(3), om.group(1) == "-", om.group(2) != ""))
        out.append(line)
    if pending:
        return cmd
    stripped = "\n".join(out)
    if _has_exec_vector(stripped):
        return cmd
    return stripped


def _is_rm_tmp_only(command: str) -> bool:
    """rm 命令的所有操作目标是否全部位于 /tmp 下（允许不带 /tmp/ 前缀）。

    只检查 rm 开头的命令；如果命令有管道/分号组合，保守返回 False。
    """
    cmd = (command or "").strip()
    if not re.match(r'\brm\b', cmd):
        return False
    if re.search(r'[;|&`]|\$\(', cmd):
        return False
    parts = cmd.split()
    paths = [p for p in parts[1:] if not p.startswith("-")]
    if not paths:
        return False
    return all(_is_tmp_path(p) for p in paths)


# ── /tmp 下清理类命令豁免 ──────────────────────────────────────
#
# 背景（2026-10-28 ETHA-49 反馈）：
#   cd /tmp && rm -rf /tmp/tft && bytedcli ... -o /tmp/tft 2>&1 | tail -
# 目标是 /tmp 下的临时目录，却整条被判「高危 shell 命令」弹窗。旧豁免
# _is_rm_tmp_only 有两条硬伤：
#   1. 要求命令以 rm 开头——`cd /tmp && rm ...` 直接不命中；
#   2. 命令里出现任意 `;&|` 组合符就放弃——「清理 + 调 CLI + 管道」永远走不到。
# 用户明确表达过「/tmp 里的文件都不用管」，/tmp 下 rm 是临时目录清理，
# 不属于不可逆的数据破坏。
#
# 新豁免按命令段（; && || | 换行）逐段判定，放行需同时满足：
#   1. 只命中破坏性规则（混入 curl|sh / eval / chmod 777 / 提权等高危即不豁免）；
#   2. 每个破坏性命中都落在「rm 且目标全在 /tmp/」的命令段内；
#   3. 没有命令替换/反引号/动态执行/后台执行（见 _TMP_EXEMPT_BAD_COMPOSE_RE）；
#   4. 不涉及提权（sudo/doas），没有 secret 环境变量引用。
#
# `cd ..` 之后的相对路径、`rm -rf tmp/x` 都不算命中 /tmp——相对路径落点取决于
# 运行时 cwd，无法静态确认，维持原判。

# 按 shell 命令分隔符切段（|| 先于 |，&& 先于 &）
_TMP_EXEMPT_SPLIT_RE = re.compile(r'\|\||&&|[;\n|&]')
# 豁免口径下仍视为「危险组合」的写法：命令替换/子 shell、反引号、动态执行、
# 后台执行（& 后跟空白）。管道 / ; / && / 丢弃输出的重定向本身不危险——
# `&&` 链和 `| tail -` 正是用户反馈里「清理 + 调 CLI + 看 tail」的正常形态。
_TMP_EXEMPT_BAD_COMPOSE_RE = re.compile(r'\$\(|`|&&\s*&|[^\s>&]&\s+|\beval\b|\bsource\b|\bexec\b')
# 丢弃输出的标准重定向（`2>/dev/null`、`&>/dev/null`、`2>&1`）：只是静音输出，
# 不产生额外写入目标，豁免口径内允许出现。
_STD_DEV_NULL_REDIRECT_RE = re.compile(
    r'(?:&|[0-9])?>>?&?\s*/dev/null|(?:&|[0-9])?>>?&[0-9]+'
)
_RM_LEADING_RE = re.compile(r'^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*rm\b\s*(.*)$', re.DOTALL)


def _is_tmp_path(p: str) -> bool:
    """/tmp 本身或 /tmp/ 下的路径（含 .. 的路径静态无法确认落点，不算）。"""
    if ".." in p.split("/"):
        return False
    return p == "/tmp" or p.startswith("/tmp/")


def _rm_segment_tmp_only(seg: str) -> bool:
    """单个命令段是否为「rm 且所有目标在 /tmp/」的形态。"""
    m = _RM_LEADING_RE.match(seg.strip())
    if not m:
        return False
    rest = m.group(1)
    if "$" in rest or "`" in rest:
        return False
    # 重定向只允许丢弃输出的标准写法；其余重定向（> file、输入 <、写到设备）
    # 说明有额外目标，超出口径。
    cleaned = _STD_DEV_NULL_REDIRECT_RE.sub(' ', rest)
    if re.search(r'[<>]', cleaned):
        return False
    targets = [t for t in cleaned.split() if not t.startswith("-")]
    if not targets:
        return False
    return all(_is_tmp_path(t) for t in targets)


def _destructive_hits(scan_cmd: str):
    """返回 scan_cmd 里所有破坏性规则的命中（保留每个命中位置）。"""
    hits = []
    for pat in _DESTRUCTIVE_PATTERNS:
        hits.extend(m for m in re.finditer(pat, scan_cmd))
    return hits


def _is_tmp_cleanup(scan_cmd: str, raw_cmd: str = "") -> bool:
    """整条命令是否为「/tmp 下清理」形态，可豁免破坏性等高危判定。

    只豁免「破坏性命中全部来自 /tmp 段内 rm」的命令；混入任何其余高危
    （curl|sh、eval、chmod 777、提权等）一律不豁免。
    """
    if not scan_cmd:
        return False
    src = raw_cmd or scan_cmd
    # 0. 除破坏性规则外还命中了其余高危：不是单纯的 /tmp 清理
    if re.search("|".join(_RISKY_PATTERNS), scan_cmd):
        return False
    # 3./4. 提权、secret 引用：一律不豁免（扫原始命令，不剥 heredoc）
    if re.search(r'(?:^|[\s;&|(])sudo(?:\s|$)|(?:^|[\s;&|(])doas(?:\s|$)', src):
        return False
    if _detect_secret_env_refs(src):
        return False
    if _TMP_EXEMPT_BAD_COMPOSE_RE.search(_shell_level_command(scan_cmd)):
        return False
    hits = _destructive_hits(scan_cmd)
    if not hits:
        return True
    # 2. 每个破坏性命中都必须落在某个「rm 且目标全在 /tmp/」的段内
    rm_spans = []
    offset = 0
    for seg in _TMP_EXEMPT_SPLIT_RE.split(scan_cmd):
        pos = scan_cmd.find(seg, offset)
        if pos < 0:
            return False
        if _rm_segment_tmp_only(seg):
            rm_spans.append((pos, pos + len(seg)))
        offset = pos + len(seg)
    for h in hits:
        if not any(s <= h.start() and h.end() <= e for s, e in rm_spans):
            return False
    return bool(rm_spans)


def _is_safe_readonly(command: str) -> bool:
    """保守判定 cmd 是否纯读、零副作用。命中可免 consent 弹窗。"""
    cmd = (command or "").strip()
    if not cmd:
        return False
    # 0. 引用 secret 环境变量的（即使只读也可能泄露密钥）不免单
    if _detect_secret_env_refs(cmd):
        return False
    # 0.5 读取路径命中敏感文件模式（.env / id_rsa / credentials 等）不免单：
    #     密钥文件的读取此前靠 consent 作为唯一人工闸门，白名单不得绕过
    if _SENSITIVE_PATH_RE.search(cmd):
        return False
    # 1. 基础白名单正则过（格式正确 + 只读命令种类）
    if not _SAFE_READONLY_CMD_RE.match(cmd):
        return False
    # 2. 危险组合符拦截：仅在「剥离 python -c 内联脚本」的 shell 层检查，
    #    避免 Python 源码字符（括号、引号）误伤。
    shell_only = _shell_level_command(cmd)
    if _DANGEROUS_COMPOSE_RE.search(shell_only):
        if not _is_allowed_echo_tail(cmd):
            return False
        # 对允许的 && echo <标识符>，再确认除了这个「一次 && echo」之外没有其他组合符
        rest = re.sub(r'&&\s*echo\s+[A-Za-z_][A-Za-z0-9_]*\s*$', '', shell_only).strip()
        if _DANGEROUS_COMPOSE_RE.search(rest):
            return False
    # 3. python -c 的额外过滤：严格结构白名单，仅放行
    #    `from pathlib import Path; print(Path('...').exists())` 路径探测形态。
    #    此前的危险特性黑名单可被 from-import 别名（from os import system、
    #    from shutil import rmtree）或方法直呼（Path(...).write_text）绕过，
    #    故不匹配 _PY_C_STRICT_RE 的一律弹窗。
    m = _STRIP_PY_C_STR_RE.search(cmd)
    if m:
        script_body = m.group(2)
        if script_body:
            # 去掉首尾一层引号
            script_body = script_body[1:-1]
        if not _PY_C_STRICT_RE.match(script_body or ""):
            return False
    return True


def _extract_dollar_vars(command: str) -> set[str]:
    """提取命令里所有 $VAR / ${VAR} 引用的变量名。"""
    refs: set[str] = set()
    for m in _DOLLAR_VAR_RE.finditer(command):
        name = m.group(1) or m.group(2)
        if name:
            refs.add(name)
    return refs


def _detect_secret_env_refs(command: str) -> list[str]:
    """命令引用了哪些已注入的 secret 环境变量，返回命中的变量名（排序）。

    与 shell 子进程注入同源（load_secret_env），确保检测口径和注入口径一致。
    """
    try:
        from ethan.core.services.secrets_store import load_secret_env
        secret_keys = set(load_secret_env().keys())
    except Exception:
        return []
    if not secret_keys:
        return []
    return sorted(_extract_dollar_vars(command) & secret_keys)


def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    """Kill 整个进程组（含孙进程），兼容进程已退出的情况。

    start_new_session=True 时子进程是进程组 leader，os.killpg 能传播 SIGKILL 给所有子进程。
    进程已退出则 getpgid 抛 ProcessLookupError，静默忽略。
    """
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    except Exception:
        pass
    try:
        proc.wait()
    except Exception:
        pass


async def _pump_and_wait(proc: asyncio.subprocess.Process, item) -> bytes:
    """读完 stdout 并等进程退出，二者合为一个可整体超时的协程。"""
    from ethan.core.live_output import pump

    raw = await pump(proc, item)
    await proc.wait()
    return raw


async def _reap(proc: asyncio.subprocess.Process) -> None:
    """杀掉进程组后真正等子进程退出（回收僵尸）。``_kill_process_group`` 是同步函数，
    里面的 ``proc.wait()`` 只是创建了一个不会执行的协程；这里补上真正的等待。"""
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
    except Exception:
        pass


async def _read_output(proc: asyncio.subprocess.Process, command: str, timeout: int) -> str:
    """读完子进程输出并等待退出，返回给模型用的完整文本。

    与改造前的 ``communicate()`` 等价：stdout 与 stderr 合流、``errors="replace"`` 解码、
    超时与取消时杀掉整个进程组。唯一的区别是**边读边把输出推给正在观看的客户端**
    （见 ``ethan.core.live_output``），让安装/构建这类长命令不再只有一个转圈。

    推送只影响客户端看到什么，不影响这里的返回值：模型拿到的仍是未经清洗的完整输出。
    没有归属信息（单轮 CLI、测试直接调用）时退化为纯读取。
    """
    from ethan.core.live_output import get_live_output_registry
    from ethan.tools.registry import CURRENT_TOOL_CALL

    owner = CURRENT_TOOL_CALL.get()
    item = None
    if owner is not None:
        run, tool_call_id = owner
        item = get_live_output_registry().open(run, tool_call_id, "shell")
    try:
        if item is None:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return stdout.decode(errors="replace").strip()
        # 读取与等待退出必须共用同一个 timeout（与 communicate() 的语义一致）：
        # 命令可能提前关闭 stdout 却继续运行（`exec 1>/dev/null; long_job &`），
        # 此时 pump 会在 EOF 立刻返回，若 wait 另起计时，配置的超时就形同虚设。
        raw = await asyncio.wait_for(_pump_and_wait(proc, item), timeout=timeout)
        # 收尾：把节流窗口里还没发出去的尾巴推完。
        tail = item.flush(force=True)
        if tail is not None:
            _push(item, tail)
        return raw.decode(errors="replace").strip()
    except asyncio.TimeoutError:
        # 超时后必须 kill 整个进程组，避免僵尸进程（如 osascript 弹权限框一直挂起）
        _kill_process_group(proc)
        await _reap(proc)
        return f"Command timed out after {timeout}s"
    except asyncio.CancelledError:
        # 用户取消工具调用时，kill 整个进程组，避免孙进程残留
        _kill_process_group(proc)
        await asyncio.shield(_reap(proc))
        raise
    finally:
        if item is not None:
            _push(item, {"tool_output_end": True, "id": item.tool_call_id, "tool": item.tool})
            get_live_output_registry().close(item)


def _push(item, event: dict) -> None:
    emit = getattr(item.run, "emit_transient", None)
    if emit is not None:
        try:
            emit(event)
        except Exception:
            pass


class ShellTool(BaseTool):
    cacheable = False  # shell 命令有副作用，结果不可缓存
    side_effect = True
    no_compress = True  # 脚本输出（如 query_devices 设备列表）需逐字给模型，压成摘要会丢 entity_id
    name = "shell"
    description = "Execute a shell command and return its output."

    def consent_check(self, command: str = "", **kwargs) -> str | None:
        # shell 可执行任意副作用操作，执行前请求授权。
        cmd = command or ""
        # 「cat 写文件」型 heredoc 的正文是纯数据（见 _strip_heredoc_data_body），
        # 剥离后再扫危险模式，避免 body 里的描述性文字（如任务说明里的
        # "git push --force"）被误判成破坏性命令。
        scan_cmd = _strip_heredoc_data_body(cmd)
        if _DANGEROUS_RE.search(scan_cmd) and not _is_tmp_cleanup(scan_cmd, cmd):
            # 高危命令：文案标红提示，且每次都问（见 consent_always）
            return f"⚠️ 高危 shell 命令，请确认：{cmd[:200]}"
        # 环境变量列举命令（env/printenv/set 等）：不需要 $VAR 就能 dump 所有 secret，
        # 每次重新授权。
        if _is_env_dump(scan_cmd):
            return f"⚠️ 命令可能泄露环境变量（含 secret），请确认：{cmd[:200]}"
        # 命令引用了 secret 环境变量：可被诱导泄露密钥（编码能绕过 mask_text），
        # 每次重新授权，让用户在弹窗里看到具体引用了哪个 secret 变量。
        # 注意：这里扫原始命令（不剥 heredoc）——body 里引用 $SECRET 写进文件，
        # 后续若被执行同样会泄露，保守不豁免。
        secret_refs = _detect_secret_env_refs(cmd)
        if secret_refs:
            return (
                f"⚠️ 命令引用了 secret 环境变量（{', '.join(secret_refs)}），"
                f"可能泄露密钥，请确认：{cmd[:200]}"
            )
        # 纯读/零副作用命令（ls 目录探测、python -c 仅 Path.exists 等）：
        # 直接放行，不弹 consent 弹窗，避免新会话首次就被拒，
        # 导致模型绕到 web_fetch 等低质量替代路径。
        if _is_safe_readonly(cmd):
            return None
        # 普通命令：文案显式告知 scope 是会话级，避免用户以为只授了卡片上那一条
        return "执行 shell 命令（授权后本会话内的所有 shell 命令都不再询问）"

    def consent_always(self, command: str = "", **kwargs) -> bool:
        # 高危命令始终重新询问，即使本会话已授权过 shell，也不计入会话放行。
        # 这是普通模式/无人值守模式的口径（破坏性 + 高危非破坏性 + 密钥泄露面）。
        # 例外：rm 操作目标全部在 /tmp/ 下时放行（含 `cd /tmp && rm ... && cmd | tail`
        # 这类组合命令，见 _is_tmp_cleanup），不反复弹窗。
        # 危险扫描用剥离 heredoc 数据正文后的命令串（同 consent_check）。
        cmd = command or ""
        scan_cmd = _strip_heredoc_data_body(cmd)
        if _DANGEROUS_RE.search(scan_cmd):
            if _is_rm_tmp_only(cmd) or _is_tmp_cleanup(scan_cmd, cmd):
                return False
            return True
        return _is_env_dump(scan_cmd) or bool(_detect_secret_env_refs(cmd))

    def consent_destructive(self, command: str = "", **kwargs) -> bool:
        # 破坏性命令（rm -rf / 格式化 / 写设备 / fork 炸弹 / 破坏性 git）：
        # 即使超级权限（auto_consent）模式也强制弹窗。其余高危（sudo / 管道执行 /
        # eval / chmod 777 / env dump / secret 引用）在超级模式下自动放行——
        # 见 agent loop 对 auto_approve 的处理。
        #
        # 例外：rm 操作目标全部在 /tmp/ 下时视为安全（临时文件清理），不弹窗，
        # 组合命令形态见 _is_tmp_cleanup。
        # 危险扫描用剥离 heredoc 数据正文后的命令串（同 consent_check）。
        cmd = command or ""
        scan_cmd = _strip_heredoc_data_body(cmd)
        if not _DESTRUCTIVE_RE.search(scan_cmd):
            return False
        if _is_rm_tmp_only(cmd) or _is_tmp_cleanup(scan_cmd, cmd):
            return False
        return True
    parameters = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "The shell command to execute.",
            },
            "timeout": {
                "type": "integer",
                "description": "Timeout in seconds (default 120). Use higher values (300-600) for package installs (brew/pip/apt).",
                "default": 120,
            },
        },
        "required": ["command"],
    }

    @staticmethod
    def _missing_bin_hint(command: str) -> str | None:
        """命令引用了已知的外部 CLI 但系统未安装时，返回友好安装引导；否则 None。

        只在该 CLI 作为独立 token 出现（首尾为空白/串边界）时才判定，避免误伤
        路径 / 参数里的子串。命中后由 run() 直接返回引导，不执行命令。
        """
        for bin_name, hint in _MISSING_BIN_HINTS.items():
            if re.search(rf"(?<!\S){re.escape(bin_name)}(?!\S)", command) and shutil.which(bin_name) is None:
                return hint
        return None

    async def run(self, command: str, timeout: int = 120) -> str:
        from ethan.tools.self_stop_guard import self_stop_error
        from ethan.tools.service_restart_guard import self_restart_error

        restart_error = self_restart_error(command)
        if restart_error:
            return restart_error
        # 防止 agent 用 curl 调 /api/chat/<当前 session>/stop 杀掉自己所在的 run
        # （2026-12-21 fe61 会话两次中断的直接原因）。
        self_stop = self_stop_error(command)
        if self_stop:
            return self_stop
        # 拦截直接访问 .secrets 目录的命令——密钥只能通过 list_secrets / get_secret 访问
        if ".secrets" in command:
            return (
                "Error: 禁止通过 shell 访问 .secrets 目录。"
                "密钥只能通过 list_secrets / get_secret 工具访问。"
                "如果密钥不存在，请提示用户用 set_secret 配置。"
            )
        # 缺失外部 CLI 依赖时给出安装引导，而不是让用户拿到晦涩的 "command not found"
        missing_hint = self._missing_bin_hint(command)
        if missing_hint:
            return missing_hint
        try:
            # 把 .secrets/*.env 的 KEY=value 注入子进程环境，脚本里可直接用 $KEY，
            # 模型上下文里从不出现明文。注入失败不影响命令执行。
            env = dict(os.environ)
            try:
                from ethan.core.services.secrets_store import load_secret_env
                env.update(load_secret_env())
            except Exception:
                pass
            # start_new_session=True 使子进程成为新会话/进程组的 leader，
            # 这样 os.killpg 可以一把杀掉整个进程组（包括 shell 派生的孙进程），
            # 避免 proc.kill() 只杀 shell 本身、子进程（python/管道/&后台）继续跑的问题。
            from ethan.core.context import get_working_dir

            # ACP client 在 session/new/load 传入 cwd；通过请求级 ContextVar 让
            # 相对路径与 shell 命令都在任务目录执行。其他渠道未设置时保持旧语义：home。
            working_dir = get_working_dir()
            cwd = os.path.expanduser(working_dir or "~")
            proc = await asyncio.create_subprocess_shell(
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                cwd=cwd,
                start_new_session=True,
            )
            output = await _read_output(proc, command, timeout)
            # 不截断，让模型自己判断哪些有用（shell 有 no_compress=True，不会被压缩）
            return output or "(no output)"
        except asyncio.CancelledError:
            # create_subprocess_shell 之后、_read_output 接管之前被取消：
            # 此时还没有 proc，无需清理，直接上抛。
            raise
