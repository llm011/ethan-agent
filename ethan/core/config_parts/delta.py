"""config 增量 diff / delta 合并纯函数。

从 core/config.py 抽出：保存时用 _diff_against_base 算出相对上次快照的变更，
再由 _apply_delta 合并到磁盘原始 dict（保留别人改的键）。这些函数无共享状态，
测试按 ethan.core.config._diff_against_base / _apply_delta patch 与调用，
门面 config.py re-export 保持路径不变。
"""
from __future__ import annotations

import functools

from pydantic import BaseModel

from ethan.core.config_parts.models import Config


class _Removed:
    """delta 里的删除标记：把盘上对应的键移除，而不是写入空值。

    不能用 None / "" / {} 代替——它们是合法的配置值，写进文件后重新加载会校验失败。
    """

    __slots__ = ()

    def __repr__(self) -> str:  # 调试时可读
        return "<removed>"


_REMOVED = _Removed()


def _diff_against_base(base: dict | None, incoming: dict, _prefix: tuple = ()) -> dict:
    """算出 incoming 相对 base 的**变更集**（浅层递归）。

    这是合并的关键：只有在 base 基础上**真的变了**的叶子，才算「我要写的东西」，
    其余一律不动。这样基于过期快照的保存就不会把别人的改动顶回去。

    规则：
      · 两边都是 dict → 递归求变更；子树无变更则不出现
      · 值相同 → 不出现
      · 其余（含 base 里没有的 key、数组整体变化）→ 取 incoming
    """
    if not isinstance(incoming, dict):
        return incoming
    if not isinstance(base, dict):
        return incoming

    delta: dict = {}
    for key, val in incoming.items():
        old = base.get(key)
        if isinstance(val, dict) and isinstance(old, dict):
            sub = _diff_against_base(old, val, (*_prefix, key))
            if sub:
                delta[key] = sub
        elif val != old:
            delta[key] = val
    # 基线里有、incoming 里没有的 key，可能是字段被改回了默认值。
    # `_config_to_raw` 用 exclude_defaults 省略默认值，所以「清空」在这里表现为
    # key 消失而不是值变空。只遍历 incoming 的话，这次修改永远进不了 delta，
    # 盘上会一直留着旧值（表现为「移除插件后仍显示已启用」）。
    #
    # 「key 不存在」本身不足以说明用户改过它，必须比较基线值与模型默认值：
    #   · 基线值 == 默认值：用户从未改过，盘上保留与否都不影响行为，不动它
    #   · 基线值 != 默认值：说明用户把它改回了默认值，需要从盘上删除
    # 模型之外的内容（自定义段、空值占位）没有默认值可比，一律保留。
    for key, old in base.items():
        if key in incoming:
            continue
        path = (*_prefix, key)
        if not _is_managed(path):
            continue  # 模型外的内容，不归这次保存管
        if _equals_default(old, path):
            continue  # 一直是默认值，不是本次修改
        if _is_wildcard_entry(path):
            delta[key] = _REMOVED  # 任意键字段下的条目整体删除，不展开到内部字段
        elif isinstance(old, dict) and old:
            # 只删到叶子：整段标记删除会连带清掉同一层里其它未改动的配置。
            delta[key] = _removal_tree(old, path)
        else:
            delta[key] = _REMOVED
    return delta


def _equals_default(value, path: tuple) -> bool:
    """盘上的值是否「全是默认值」。

    盘上的值是 YAML 读出来的普通字典/列表，而模型的默认值可能是嵌套模型对象，
    两者不能直接用 == 比较。这里把盘上的值按模型校验后再序列化：
    序列化会省略等于默认值的字段，所以结果为空就说明它全是默认值。

    模型外的字段、以及任意键字段下的条目没有默认值可比，返回 False。
    """
    from typing import get_args, get_origin

    from pydantic import BaseModel

    model = Config
    for depth, name in enumerate(path):
        if name is _ANY_KEY:
            continue  # 通配符那一层：条目名由用户命名，直接进入条目内部
        info = model.model_fields.get(name)
        if info is None:
            return False  # 任意键字段下的条目，没有各自的默认值
        annotation = info.annotation
        if get_origin(annotation) is dict:
            if depth == len(path) - 1:
                return value == info.get_default(call_default_factory=True)
            inner = get_args(annotation)[1]
            if not (isinstance(inner, type) and issubclass(inner, BaseModel)):
                # 条目内部不是模型（如 task_rules 的值是 str），没有默认值可比。
                # 不能把 str 当成模型继续取 model_fields，否则这里会抛异常，
                # save_config 捕获后退化为整体覆盖，会清掉自定义段和空值。
                return False
            model = inner  # 进入条目内部的模型
            continue
        if depth == len(path) - 1:
            if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
                # 普通字段：直接与字段自己的默认值比较。
                return value == info.get_default(call_default_factory=True)
            # 嵌套模型：盘上是普通字典，默认值是模型对象，不能直接比较。
            # 按模型校验后序列化，序列化会省略等于默认值的字段，结果为空即全是默认值。
            try:
                validated = annotation.model_validate(value)
            except Exception:
                return False  # 盘上的值不合法，交给后续流程按修改处理
            return not _config_to_raw_partial(validated)
        if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
            return False
        model = annotation
    return False


def _config_to_raw_partial(model: BaseModel) -> dict:
    """把单个嵌套配置模型序列化，语义与 _config_to_raw 对该段的处理一致。"""
    return model.model_dump(exclude_defaults=True, exclude_none=True)


_ANY_KEY = object()  # 受管路径里的通配符：匹配任意一个键名


def _is_managed(path: tuple) -> bool:
    """判断一个字段路径是否由配置模型管理。

    普通字段按精确路径匹配；任意键字段（如 providers、task_rules）下的条目名
    由用户命名，在受管路径里登记为通配符，匹配时可以对应任意一个键名。
    """
    if path in _managed_paths():
        return True
    return any(
        len(pattern) == len(path)
        and all(p is _ANY_KEY or p == a for p, a in zip(pattern, path))
        for pattern in _managed_paths()
    )


@functools.lru_cache(maxsize=1)
def _managed_paths() -> frozenset[tuple]:
    """配置模型声明的全部字段路径（含嵌套），用于判断某个键是否由模型管理。"""
    from typing import get_args, get_origin

    from pydantic import BaseModel

    def collect(model, prefix):
        paths = set()
        for name, info in model.model_fields.items():
            annotation = info.annotation
            path = (*prefix, name)
            paths.add(path)
            if get_origin(annotation) is dict:
                # 任意键字段：其下的键由用户命名，无法预先枚举，登记为通配。
                paths.add((*path, _ANY_KEY))
                # 条目内部若也是模型（如 providers.<name>.api_key），其字段是模型定义好的，
                # 同样登记为受管，这样条目内部字段的删除和改回默认值才能被识别。
                inner = get_args(annotation)[1]
                if isinstance(inner, type) and issubclass(inner, BaseModel):
                    paths |= collect(inner, (*path, _ANY_KEY))
            elif isinstance(annotation, type) and issubclass(annotation, BaseModel):
                paths |= collect(annotation, path)
        return paths

    return frozenset(collect(Config, ()))


def _removal_tree(node: dict, prefix: tuple) -> dict:
    """把一段基线内容变成「每个叶子都是删除标记」的嵌套 dict。"""
    tree: dict = {}
    for key, val in node.items():
        path = (*prefix, key)
        if not _is_managed(path) or _equals_default(val, path):
            continue  # 模型外的内容、以及一直是默认值的字段，都不删
        if _is_wildcard_entry(path):
            tree[key] = _REMOVED  # 任意键字段下的条目整体删除，不展开到内部字段
        else:
            tree[key] = _removal_tree(val, path) if isinstance(val, dict) and val else _REMOVED
    return tree


def _is_wildcard_entry(path: tuple) -> bool:
    """该路径是否是任意键字段下的直接条目（如 providers.b、task_rules.coding）。"""
    return len(path) >= 2 and (*path[:-1], _ANY_KEY) in _managed_paths()


def _apply_delta(on_disk: dict, delta: dict) -> dict:
    """把变更集叠加到盘上内容，返回最终要写的数据。"""
    if not isinstance(on_disk, dict):
        return delta
    merged = dict(on_disk)
    for key, val in delta.items():
        if val is _REMOVED:
            merged.pop(key, None)
        elif isinstance(val, dict):
            current = merged.get(key)
            if not isinstance(current, dict):
                # 盘上没有这一段（或已被外部改成非 dict）：其中的删除是空操作。
                # 不能把删除树原样赋值，否则内部标记会被写进 YAML 导致文件无法读取。
                current = {}
            applied = _apply_delta(current, val)
            if not applied and key not in merged:
                continue  # 整段都是删除且盘上本来就没有，不必创建空容器
            merged[key] = applied
        else:
            merged[key] = val
    # 删完叶子后可能留下空容器（如 `web_fetch: {}`）。它们不承载任何配置，
    # 留着会让「同样的状态」在两次保存间产生不同的文件内容。
    # 只清理本次 delta 触碰到的键，不动用户配置里原本就有的空容器。
    return {key: val for key, val in merged.items()
            if not (isinstance(val, dict) and not val
                    and key in delta and isinstance(delta[key], dict))}


