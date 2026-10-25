"""Incremental chapter progress; metadata and plans only, never thesis body."""
from collections import Counter
from app.workspaces.draft_memory import MEMORY_FORMAT


def chapter_text(chapter):
    status = "已从当前草稿移除" if chapter.get("removed") else chapter["status"]
    return "\n".join([
        f"状态：{status}" + ("（自动建议，待确认）" if not chapter.get("confirmed") and status != "待复核" else ""),
        f"写作思路：{chapter['thinking']}", f"已完成：{chapter['completed']}",
        f"待完成／核对：{chapter['remaining']}", f"下一步：{chapter['next_action']}",
        f"正文引用：`{chapter['path']}` 第 {chapter['line']} 行；来源草稿修订 {chapter['source_revision']}。",
        "正文保存在草稿版本中；进度不代表编译成功或正式正文已接受。",
    ])


def sync_chapters(sections, indexed, revision):
    """Reuse unchanged chapters and retain human plans across edits and renames."""
    result = {key: dict(value) for key, value in sections.items()}
    previous = {value['chapter']['id']: (key, value) for key, value in sections.items() if value.get('chapter')}
    active_ids = {item['id'] for item in indexed['chapters']}
    old_hashes = Counter(value['chapter'].get('body_hash') for _, value in previous.values())
    new_hashes = Counter(item['body_hash'] for item in indexed['chapters'])
    matched = set()
    for item in indexed['chapters']:
        old_key, old = previous.get(item['id'], (None, {}))
        if not old and old_hashes[item['body_hash']] == new_hashes[item['body_hash']] == 1:
            # A title/path change with the same unique body keeps its planning.
            match = next(((key, value) for identity, (key, value) in previous.items()
                if identity not in active_ids and identity not in matched
                and value['chapter'].get('body_hash') == item['body_hash']), None)
            if match:
                old_key, old = match
        prior = old.get('chapter', {})
        if prior:
            matched.add(prior['id'])
        changed = prior.get('source_hash') != item['source_hash'] or prior.get('removed', False)
        relocated = any(prior.get(key) != item[key] for key in ('path', 'line', 'ranges'))
        chapter = {**prior, **item, 'removed': False, 'observed_revision': revision,
            'source_revision': revision if changed or relocated else prior.get('source_revision', revision),
            'format': MEMORY_FORMAT}
        if not prior:
            chapter.update(status=item['suggested_status'], confirmed=False,
                thinking='建议：' + ('按“' + ' → '.join(item['subsections'][:8]) + '”组织论述。' if item['subsections'] else '围绕本章主题补充问题、论据与结论。'),
                completed=f"已保存本章文字；静态识别 {len(item['subsections'])} 个小节。内容质量尚待人工核对。",
                remaining=f"存在 {item['todo_count']} 处显式待补标记。" if item['todo_count'] else '未发现显式待补标记；仍需核对论证、引用与研究事实。',
                next_action='建议：核对本章内容与来源，确认完成情况。')
        elif changed:
            if prior.get('confirmed') or prior.get('status') == '已确认':
                chapter.update(status='待复核', confirmed=False)
            elif not prior.get('human_progress'):
                chapter['status'] = item['suggested_status']
            if not prior.get('human_progress'):
                chapter['thinking'] = '建议：' + ('按“' + ' → '.join(item['subsections'][:8]) + '”组织论述。' if item['subsections'] else '围绕本章主题补充问题、论据与结论。')
                chapter['completed'] = f"已保存本章文字；静态识别 {len(item['subsections'])} 个小节。内容质量尚待人工核对。"
                chapter['remaining'] = (f"存在 {item['todo_count']} 处显式待补标记。" if item['todo_count'] else '内容已变化；需重新核对论证、引用与研究事实。')
            chapter['next_action'] = '正文已变化，请复核此前的进度判断。' if prior.get('confirmed') else chapter['next_action']
        key = '章节进度：' + item['title']
        if key in result and key != old_key:
            key += f"（{item['path']}:{item['line']}）"
        if old_key:
            result.pop(old_key, None)
        # Free-form human notes are preserved separately from current status.
        human_note = old.get('human_note', '')
        if old.get('owner') == 'human' and old.get('content') != chapter_text(prior) and not human_note:
            human_note = old.get('content', '')
        content = chapter_text(chapter)
        if human_note:
            content += '\n\n人工补充记录（历史判断以当前状态为准）：\n' + human_note
        result[key] = {'content': content, 'owner': old.get('owner', 'agent'), 'chapter': chapter,
            **({'human_note': human_note} if human_note else {})}
    for identity, (key, old) in previous.items():
        if identity in active_ids or identity in matched:
            continue
        chapter = {**old['chapter'], 'removed': True, 'observed_revision': revision}
        content = chapter_text(chapter)
        if old.get('human_note'):
            content += '\n\n人工补充记录：\n' + old['human_note']
        result[key] = {**old, 'content': content, 'chapter': chapter}
    return result


def chapter_view(sections):
    return [value['chapter'] for value in sections.values() if value.get('chapter')]
