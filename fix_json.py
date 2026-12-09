import os
import json

download_root = r'g:\save\testmp3\download'
fixed = 0
total = 0

for root, dirs, files in os.walk(download_root):
    for f in files:
        if f.endswith('.json'):
            total += 1
            filepath = os.path.join(root, f)
            try:
                with open(filepath, 'r', encoding='utf-8') as fh:
                    meta = json.load(fh)
                need_fix = False
                if isinstance(meta.get('name'), str):
                    if '\\u' in name or any(ord(c) > 127 for c in name):
                        need_fix = True
                if isinstance(meta.get('artist'), str):
                    if '\\u' in artist or any(ord(c) > 127 for c in artist):
                        need_fix = True
                
                if need_fix:
                    try:
                        # 使用 raw_unicode_escape 解码，再转 utf-8
                        meta['name'] = meta['name'].encode('raw_unicode_escape').decode('utf-8', errors='replace')
                        meta['artist'] = meta['artist'].encode('raw_unicode_escape').decode('utf-8', errors='replace')
                        with open(filepath, 'w', encoding='utf-8') as fh:
                            json.dump(meta, fh, ensure_ascii=False, indent=2)
                        fixed += 1
                    except Exception as e:
                        print(f'修复失败 {filepath}: {e}')
            except Exception as e:
                print(f'读取失败 {filepath}: {e}')

print(f'总数: {total}, 修复数: {fixed}')