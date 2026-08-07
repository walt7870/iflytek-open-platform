"""实时与非实时转写共用的声纹参数规范化。"""


def normalize_feature_ids(value, max_count=64) -> str:
    if isinstance(value, (list, tuple)):
        items = value
    else:
        items = str(value or '').split(',')
    normalized = list(dict.fromkeys(str(item).strip() for item in items if str(item).strip()))
    if len(normalized) > max_count:
        raise ValueError(f'声纹 ID 最多支持 {max_count} 个')
    return ','.join(normalized)
