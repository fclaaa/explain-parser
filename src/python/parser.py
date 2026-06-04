"""SQL 执行计划解析引擎 — 主入口"""
import sys, json, os, re
from collections import defaultdict

# ANSI 颜色
R = '\033[91m'     # 红
Y = '\033[93m'     # 黄
G = '\033[92m'     # 绿
C = '\033[96m'     # 青
B = '\033[1m'      # 粗体
N = '\033[0m'      # 重置
DIM = '\033[2m'    # 灰色


def detect_engine(text):
    """自动检测 SQL 引擎"""
    first = text[:500].lower()
    # Hive
    if re.search(r'stage\s*-\s*\d+.*root\s+stage|stage\s+plans?:|map\s+reduce\s*\n', first) \
       or 'stage dependencies:' in first:
        return 'hive'
    # MySQL FORMAT=JSON
    if text.strip().startswith('{') and '"query_block"' in text[:200]:
        return 'mysql_json'
    # MySQL FORMAT=TREE
    if re.search(r'->\s+\w+.*\(cost=[\d.]+.*rows=[\d.]+\)', first):
        return 'mysql_tree'
    # MySQL tabular
    if re.search(r'\|?\s*id\s*\|?\s*select_type\s*\|?\s*table\s*\|', first, re.IGNORECASE):
        return 'mysql'
    # Spark SQL
    if re.search(r'==\s*(Physical|Optimized|Analyzed|Parsed)\s*(Logical|Physical)?\s*Plan\s*==', first, re.IGNORECASE):
        return 'spark'
    # StarRocks / Doris
    full_check = text[:1500].lower()
    if re.search(r'plan\s+fragment|olap\s+scan|be_number', full_check, re.IGNORECASE):
        if re.search(r'starrocks|hll|bitmap|roaring|rollup:|preaggregation|cardinality[\s=]', full_check, re.IGNORECASE):
            return 'starrocks'
        return 'doris'
    return 'unknown'


def parse(text):
    """主解析函数"""
    engine = detect_engine(text)

    if engine == 'hive':
        result = parse_hive(text)
    elif engine == 'mysql':
        result = parse_mysql(text)
    elif engine == 'mysql_json':
        result = parse_mysql_json(text)
    elif engine == 'mysql_tree':
        result = parse_mysql_tree(text)
    elif engine in ('starrocks', 'doris'):
        result = parse_olap(text, engine)
    elif engine == 'spark':
        result = parse_spark(text)
    else:
        result = {
            'engine': 'Unknown',
            'issues': [{'level': 'warn', 'msg': '无法自动识别执行计划格式'}]
        }

    result['engine'] = engine.upper()
    result['color_output'] = render_colored(result)
    return result


# ─── 解析函数 ───

def parse_hive(text):
    issues = []
    stages = []
    stage_deps = []
    total_rows = 0

    # Stage Dependencies
    dep_match = re.search(r'STAGE DEPENDENCIES:(.*?)(?=STAGE PLANS:|$)', text, re.DOTALL)
    if dep_match:
        for m in re.finditer(r'(Stage-\d+)\s+(is a root stage|depends on.*?)(?:\n|$)', dep_match.group(1)):
            stage_deps.append({'stage': m.group(1), 'dep': m.group(2).strip()})

    # Stage Plans
    plan_section = text
    sp = re.search(r'STAGE PLANS:(.*)', text, re.DOTALL)
    if sp:
        plan_section = sp.group(1)

    for block in re.split(r'\n\s*Stage:\s*', plan_section):
        if not block.strip():
            continue
        stage_name = block.split('\n')[0].strip()
        if not re.match(r'Stage-\d+', stage_name):
            continue
        body = '\n'.join(block.split('\n')[1:])

        st = {'name': stage_name, 'type': '', 'tables': [], 'operators': [], 'estimated_rows': 0, 'issues': []}
        if 'Map Reduce' in body:
            st['type'] = 'MapReduce'
        elif 'Map' in body:
            st['type'] = 'Map Only'
        elif 'Reduce' in body:
            st['type'] = 'Reduce Only'

        # 提取表
        for tm in re.finditer(r'alias:\s*(\S+)', body):
            st['tables'].append(tm.group(1))
        # 提取行数
        rows_found = re.findall(r'Num rows:\s*([\d,]+)', body)
        if rows_found:
            st['estimated_rows'] = max(int(r.replace(',', '')) for r in rows_found)
            total_rows += st['estimated_rows']

        # 提取操作符链
        ops_order = ['TableScan', 'Filter Operator', 'Select Operator', 'Join Operator',
                      'Group By Operator', 'Reduce Output Operator', 'Order By Operator',
                      'Sort Operator', 'File Output Operator']
        for op in ops_order:
            if op in body:
                extra = ''
                if op == 'TableScan':
                    m = re.search(r'alias:\s*(\S+)', body)
                    if m:
                        extra = f' 表={m.group(1)}'
                if op == 'Filter Operator':
                    m = re.search(r'predicate:\s*(.*?)(?:\s*\(type:|$)', body)
                    if m:
                        extra = f' {m.group(1)[:40]}'
                if op == 'Join Operator':
                    m = re.search(r'(Inner Join|Left Outer|Right Outer|Full Outer|Cross Join)', body, re.IGNORECASE)
                    if m:
                        extra = f' [{m.group(1)}]'
                        if 'Cross' in m.group(1):
                            st['issues'].append({'level': 'high', 'msg': f'{stage_name}: 笛卡尔积 JOIN'})
                st['operators'].append(op + extra)

        if st['estimated_rows'] > 1_000_000:
            st['issues'].append({
                'level': 'high',
                'msg': f'{stage_name}: 扫描 {st["estimated_rows"]:,} 行，建议检查分区裁剪'
            })
        if st['estimated_rows'] > 500_000 and 'Order By' in body:
            st['issues'].append({
                'level': 'warn',
                'msg': f'{stage_name}: 全量排序 {st["estimated_rows"]:,} 行，可能 OOM'
            })

        issues.extend(st['issues'])
        stages.append(st)

    if total_rows > 10_000_000:
        issues.insert(0, {'level': 'high', 'msg': f'总扫描行数 {total_rows:,}，考虑加分区/分桶过滤'})

    return {'engine': 'Hive', 'stages': stages, 'stage_deps': stage_deps,
            'issues': issues, 'summary': {'total_stages': len(stages), 'total_rows': total_rows,
                                           'issues_count': len(issues)}}


def parse_mysql(text):
    rows_data = []
    for line in text.split('\n'):
        if not line.strip() or line.strip().startswith('+'):
            continue
        clean = line.strip()
        if clean.startswith('|'): clean = clean[1:]
        if clean.endswith('|'): clean = clean[:-1]
        cells = [c.strip() for c in clean.split('|')]

        if cells and cells[0].lower() == 'id' and len(cells) >= 4:
            continue
        if len(cells) >= 4:
            rows_data.append(cells)

    tables = []
    issues = []
    for cells in rows_data:
        row_str = cells[8].replace(',', '') if len(cells) > 8 else '0'
        try:
            rows_count = int(row_str)
        except ValueError:
            rows_count = 0

        t = {
            'id': cells[0] if len(cells) > 0 else '',
            'select_type': cells[1] if len(cells) > 1 else '',
            'table': cells[2] if len(cells) > 2 else '',
            'type': cells[3] if len(cells) > 3 else '',
            'possible_keys': cells[4] if len(cells) > 4 else '',
            'key': cells[5] if len(cells) > 5 else '',
            'rows': rows_count,
            'Extra': cells[9] if len(cells) > 9 else '',
        }

        if t['type'] == 'ALL':
            issues.append({'level': 'high', 'msg': f'{t["table"]}: 全表扫描 {rows_count:,} 行 (type=ALL)'})
        elif t['type'] == 'index':
            issues.append({'level': 'warn', 'msg': f'{t["table"]}: 索引全扫 {rows_count:,} 行'})

        if t['possible_keys'] and t['possible_keys'] != 'NULL' and (not t['key'] or t['key'] == 'NULL'):
            issues.append({'level': 'warn', 'msg': f'{t["table"]}: 有可用索引({t["possible_keys"]})但未使用'})
        if 'Using filesort' in t.get('Extra', ''):
            issues.append({'level': 'warn', 'msg': f'{t["table"]}: Using filesort — 考虑加复合索引'})
        if 'Using temporary' in t.get('Extra', ''):
            issues.append({'level': 'warn', 'msg': f'{t["table"]}: Using temporary — GROUP BY 考虑加索引'})

        tables.append(t)

    return {'engine': 'MySQL', 'tables': tables, 'issues': issues,
            'summary': {'total_tables': len(tables), 'issues_count': len(issues)}}


def parse_mysql_json(text):
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {'engine': 'MySQL JSON', 'issues': [{'level': 'warn', 'msg': 'JSON 解析失败'}]}

    qb = data.get('query_block', {})
    issues = []
    tables = []

    def walk(node, depth=0):
        if 'table' in node:
            tbl = node['table']
            t = {
                'id': depth + 1,
                'table': tbl.get('table_name', '?'),
                'type': tbl.get('access_type', '?'),
                'rows': tbl.get('rows_examined_per_scan', 0),
                'key': tbl.get('key', '') or '',
                'Extra': tbl.get('attached_condition', '') or '',
            }
            tables.append(t)
            if t['type'] == 'ALL':
                issues.append({'level': 'high', 'msg': f'{t["table"]}: 全表扫描 {t["rows"]:,} 行'})
        if 'nested_loop' in node:
            for nl in node['nested_loop']:
                walk(nl, depth + 1)

    walk(qb)
    return {'engine': 'MySQL JSON', 'tables': tables, 'issues': issues,
            'summary': {'total_tables': len(tables), 'issues_count': len(issues)}}


def parse_mysql_tree(text):
    lines = []
    issues = []
    for line in text.strip().split('\n'):
        s = line.strip()
        if not s:
            continue
        cost_m = re.search(r'cost=([\d.]+)', s)
        rows_m = re.search(r'rows=([\d.]+)', s)
        cost = float(cost_m.group(1)) if cost_m else 0
        rows = float(rows_m.group(1)) if rows_m else 0
        lines.append({'text': s, 'cost': cost, 'rows': rows})

        if ('table scan' in s.lower() or 'table: ' in s.lower()) and rows > 100_000:
            issues.append({'level': 'high', 'msg': f'全表扫描 ({rows:,.0f} 行): {s[:50]}'})
        if 'filesort' in s.lower():
            issues.append({'level': 'warn', 'msg': f'filesort: {s[:50]}'})
        if 'temporary' in s.lower():
            issues.append({'level': 'warn', 'msg': f'临时表: {s[:50]}'})

    return {'engine': 'MySQL TREE', 'lines': lines, 'issues': issues,
            'summary': {'total_lines': len(lines), 'issues_count': len(issues)}}


def parse_olap(text, engine):
    fragments = []
    scans = []
    issues = []
    total_scans = 0

    parts = re.split(r'\n\s*(PLAN FRAGMENT \d+)', text)
    i = 1
    while i < len(parts):
        frag_name = parts[i].strip()
        frag_body = parts[i + 1] if i + 1 < len(parts) else ''
        i += 2

        frag = {'name': frag_name, 'partition': '', 'nodes': []}

        pm = re.search(r'PARTITION:\s*(.*?)(?:\n|$)', frag_body)
        if pm:
            frag['partition'] = pm.group(1).strip()

        # 提取节点
        for nm in re.finditer(r'(\d+):(\w+)\s*(.*?)(?=\n\d+:\w+|\n\s*\n|$)', frag_body, re.DOTALL):
            node_id = nm.group(1)
            node_type = nm.group(2)
            detail = nm.group(3).strip()[:120]
            full_detail = nm.group(3).strip()[:500]

            node = {'id': node_id, 'type': node_type, 'detail': detail}

            if 'SCAN_NODE' in node_type:
                card_m = re.search(r'cardinality[\s=]*(\d+)', full_detail, re.IGNORECASE)
                if card_m:
                    node['rows'] = int(card_m.group(1))
                    total_scans += node['rows']
                    frag['node_rows'] = frag.get('node_rows', 0) + node['rows']

            frag['nodes'].append(node)

        if re.search(r'EXCHANGE', frag_body):
            frag['has_exchange'] = True

        fragments.append(frag)
        if frag.get('node_rows', 0) > 1_000_000:
            issues.append({'level': 'high', 'msg': f'{frag_name}: 扫描 {frag["node_rows"]:,} 行（大表全扫）'})

    engine_name = 'StarRocks' if engine == 'starrocks' else 'Doris'
    return {
        'engine': engine_name, 'fragments': fragments,
        'scans': scans, 'issues': issues,
        'summary': {'fragments': len(fragments), 'total_scan_rows': total_scans, 'issues_count': len(issues)}
    }


# ─── Spark SQL ───

SPARK_HIGH_RISK_OPS = {
    'CartesianProduct', 'CrossJoin', 'CollectLimit',
}

SPARK_SHUFFLE_OPS = {
    'ShuffleExchange', 'Exchange', 'BroadcastExchange', 'ShuffledHashJoin',
    'SortMergeJoin', 'Sort', 'HashAggregate', 'ObjectHashAggregate',
}

SPARK_JOIN_OPS = {
    'Join', 'SortMergeJoin', 'BroadcastHashJoin', 'ShuffledHashJoin',
    'BroadcastNestedLoopJoin',
}

SPARK_SCAN_OPS = {
    'Scan', 'FileScan', 'DataSourceV2Relation', 'Relation',
    'HiveTableRelation', 'JDBCRelation',
}


def parse_spark(text):
    """解析 Spark SQL 执行计划"""
    issues = []
    all_ops = []
    sections = []

    # 按 == section == 分割
    parts = re.split(r'(==\s+.+?\s+==)', text, flags=re.MULTILINE)
    i = 1
    while i < len(parts):
        header = parts[i].strip().strip('=').strip()
        body = parts[i + 1] if i + 1 < len(parts) else ''
        body = body.strip()
        i += 2

        if not body:
            continue

        ops = _parse_spark_tree(body)
        sec_issues = _analyze_spark_ops(ops, header)

        sections.append({
            'type': header,
            'operators': [o for o in ops if o.get('name')],
            'operator_count': len(ops),
        })
        all_ops.extend(ops)
        issues.extend(sec_issues)

    # 去重 issue（相同 msg 只保留一次）
    seen = set()
    deduped = []
    for iss in issues:
        if iss['msg'] not in seen:
            seen.add(iss['msg'])
            deduped.append(iss)
    issues = deduped

    # 统计操作符频次
    op_counts = defaultdict(int)
    for op in all_ops:
        if op.get('name'):
            op_counts[op['name']] += 1

    shuffle_count = sum(op_counts.get(op, 0) for op in SPARK_SHUFFLE_OPS)
    join_count = sum(op_counts.get(op, 0) for op in SPARK_JOIN_OPS)
    scan_count = sum(op_counts.get(op, 0) for op in SPARK_SCAN_OPS)

    return {
        'engine': 'SPARK',
        'sections': sections,
        'operators': [{'name': n, 'count': c} for n, c in sorted(op_counts.items(), key=lambda x: -x[1])],
        'issues': issues,
        'summary': {
            'sections': len(sections),
            'operators': len(all_ops),
            'shuffles': shuffle_count,
            'joins': join_count,
            'scans': scan_count,
            'issues_count': len(issues),
        }
    }


def _parse_spark_tree(body):
    """解析 Spark 树形结构算子"""
    operators = []
    for line in body.split('\n'):
        raw = line.rstrip()
        stripped = raw.strip()
        if not stripped:
            continue

        # 计算缩进深度（按2字符一级）
        display = raw.replace('\t', '  ')
        indent_chars = len(display) - len(display.lstrip())
        depth = indent_chars // 2

        # 去除树形符号：+-  :-  :  +-  :  :-
        clean = re.sub(r'^[\s:+\-|]+', '', stripped)
        # 去除 WholeStageCodegen 标记 *(N)
        clean = re.sub(r'^\*\(\d+\)\s*', '', clean)

        # 尝试提取 操作符名 (节点ID)
        m = re.match(r'(\w+)\s*\((\d+)\)', clean)
        op = {'depth': depth, 'line': stripped}
        if m:
            op['name'] = m.group(1)
            op['id'] = int(m.group(2))
            op['detail'] = clean[m.end():].strip()
        else:
            # 没有 ID 的节点（如 Relation, Union 的详细信息行）
            name_match = re.match(r'(\w+)', clean)
            op['name'] = name_match.group(1) if name_match else clean[:20]
            op['detail'] = clean[len(op['name']):].strip()

        operators.append(op)

    return operators


def _analyze_spark_ops(ops, section_name):
    """检测 Spark 执行计划问题"""
    issues = []

    # 收集各级算子
    names = [o.get('name', '') for o in ops]
    details = [o.get('detail', '') for o in ops]

    # 1. 高危算子
    for op in ops:
        if op.get('name') in ('CartesianProduct', 'CrossJoin'):
            issues.append({
                'level': 'high',
                'msg': f'{section_name}: 笛卡尔积 {op["name"]}({op.get("id","")}) — 建议检查 JOIN 条件'
            })
        if op.get('name') == 'CollectLimit':
            issues.append({
                'level': 'high',
                'msg': f'{section_name}: CollectLimit — 全量数据收集，大数据量下 OOM 风险'
            })

    # 2. Shuffle 次数过多
    shuffle_ops = [o for o in ops if o.get('name') in SPARK_SHUFFLE_OPS]
    if len(shuffle_ops) >= 5:
        issues.append({
            'level': 'warn',
            'msg': f'{section_name}: {len(shuffle_ops)} 次 Shuffle — 考虑减少 Stage 数量或调大 shuffle.partitions'
        })

    # 3. SortMergeJoin 无 hint
    smj = [o for o in ops if o.get('name') == 'SortMergeJoin']
    if smj:
        issues.append({
            'level': 'warn',
            'msg': f'{section_name}: {len(smj)} 个 SortMergeJoin — 大数据倾斜可加 /*+ BROADCAST(hash) */'
        })

    # 4. Exchange 数量
    exchange_ops = [o for o in ops if o.get('name') == 'Exchange']
    if len(exchange_ops) >= 3:
        issues.append({
            'level': 'warn',
            'msg': f'{section_name}: {len(exchange_ops)} 次 Exchange — 大量网络传输，考虑缓存中间结果'
        })

    # 5. 大表扫描无过滤
    for op in ops:
        if op.get('name') in SPARK_SCAN_OPS:
            detail = op.get('detail', '')
            # 检查是否带了 partition filters / limit
            has_filter = any(kw in detail.upper() for kw in ['WHERE', 'FILTER', 'PREDICATE', 'PUSHED'])
            has_limit = 'limit' in detail.lower()
            if not has_filter and not has_limit:
                # 只有深度较大的表扫描才标记（避免误报子查询扫描）
                if op.get('depth', 0) >= 2:
                    issues.append({
                        'level': 'warn',
                        'msg': f'{section_name}: {op["name"]} — 无分区过滤的大表扫描'
                    })

    # 6. Window 算子
    window_ops = [o for o in ops if 'Window' in o.get('name', '')]
    if len(window_ops) >= 2:
        issues.append({
            'level': 'warn',
            'msg': f'{section_name}: 多个 Window 算子 ({len(window_ops)}), 性能开销较大'
        })

    return issues


# ─── 彩色渲染 ───

def render_colored(result):
    engine = result.get('engine', '?')
    issues = result.get('issues', [])
    out = []

    # 标题
    out.append(f"{B}{'=' * 60}{N}")
    out.append(f"{B}  {engine} 执行计划分析{N}")
    out.append(f"{B}{'=' * 60}{N}")

    # 概要
    summary = result.get('summary', {})
    parts = []
    for k, v in summary.items():
        if isinstance(v, int) and v > 0:
            tag = {'total_stages': 'Stage', 'total_tables': '表', 'fragments': 'Fragment'}.get(k, k)
            parts.append(f"{tag}: {v}")
    if parts:
        out.append(f"  {'  '.join(parts)}")

    high = len([i for i in issues if i['level'] == 'high'])
    warn = len([i for i in issues if i['level'] == 'warn'])
    out.append(f"  {'⚠️' if high else '✅'} 高危 {R if high else ''}{high}{N}  注意 {Y}{warn}{N}")
    out.append('')

    # Stage 详情 (Hive)
    for st in result.get('stages', []):
        row_color = R if st['estimated_rows'] > 1_000_000 else (Y if st['estimated_rows'] > 100_000 else G)
        out.append(f"{DIM}{'─' * 56}{N}")
        out.append(f"  {B}{st['name']}{N}  {st['type']}  {row_color}{st['estimated_rows']:,} rows{N}")
        if st.get('tables'):
            out.append(f"    表: {', '.join(st['tables'][:3])}")
        if st.get('operators'):
            for op in st['operators'][:6]:
                out.append(f"    ├─ {op}")
        out.append('')

    # Fragment 详情 (StarRocks/Doris)
    for frag in result.get('fragments', []):
        out.append(f"{DIM}{'─' * 56}{N}")
        out.append(f"  {B}{frag['name']}{N}")
        if frag.get('partition'):
            out.append(f"    分区: {frag['partition']}")
        if frag.get('has_exchange'):
            out.append(f"    跨节点数据交换")
        node_rows = frag.get('node_rows', 0)
        if node_rows:
            out.append(f"    扫描行数: {node_rows:,}")
        for n in frag.get('nodes', [])[:3]:
            r_color = R if n.get('rows', 0) > 1_000_000 else ''
            node_type_name = n['type']
            rows_info = f'  {r_color}{n.get("rows",0):,} rows{N}' if n.get('rows') else ''
            out.append(f"    ├─ {C if 'SCAN' in node_type_name else ''}{node_type_name}({n['id']}){N}{rows_info}")
        out.append('')

    # Spark 详情
    for sec in result.get('sections', []):
        out.append(f"{DIM}{'─' * 56}{N}")
        out.append(f"  {B}{sec['type']}{N}  ({sec['operator_count']} 个算子)")
        for op in sec.get('operators', [])[:8]:
            name = op.get('name', '?')
            oid = op.get('id', '')
            detail = op.get('detail', '')[:60]
            # 着色
            color = ''
            if name in ('CartesianProduct', 'CrossJoin', 'CollectLimit'):
                color = R
            elif name in SPARK_SHUFFLE_OPS:
                color = Y
            elif name in SPARK_SCAN_OPS:
                color = C
            line = f"    {'  ' * min(op.get('depth', 0), 4)}"
            if oid:
                line += f"{color}{name}({oid}){N}"
            else:
                line += f"{color}{name}{N}"
            if detail:
                line += f" {DIM}{detail}{N}"
            out.append(line)
        out.append('')

    # 表格 (MySQL)
    for t in result.get('tables', []):
        tc = R if t['type'] == 'ALL' else (Y if t['type'] == 'index' else G)
        rc = R if t['rows'] > 100_000 else (Y if t['rows'] > 10_000 else '')
        extra = t.get('Extra', '')[:20]
        if 'Using filesort' in extra:
            extra = f'{Y}filesort{N}'
        elif 'Using temporary' in extra:
            extra = f'{Y}temporary{N}'
        out.append(f"  {t['id']}  {t['table']:<16}  {tc}{t['type']:<7}{N}  {rc}{t['rows'] or 0:>7,}{N}  {C if t.get('key') else DIM}{t.get('key','—') or '—':<12}{N}  {extra}")

    # TREE (MySQL TREE)
    for line in result.get('lines', []):
        cost_color = R if line['cost'] > 10000 else (Y if line['cost'] > 1000 else DIM)
        rows_color = R if line['rows'] > 100_000 else (Y if line['rows'] > 10_000 else DIM)
        out.append(f"  {line['text']}")

    out.append('')
    out.append(f"{B}  {'═' * 56}{N}")

    # 问题
    if issues:
        out.append(f"{B}  🔍 问题 ({len(issues)}){N}")
        for iss in issues:
            tag = f"{R}[高危]{N}" if iss['level'] == 'high' else f"{Y}[注意]{N}"
            out.append(f"  {tag} {iss['msg']}")
    else:
        out.append(f"{G}  未发现明显问题{N}")

    return '\n'.join(out)


# ─── 主入口 ───

if __name__ == '__main__':
    if '--json' in sys.argv:
        text = sys.stdin.read()
        result = parse(text)
        # 移除 color_output 避免 JSON 过大
        result.pop('color_output', None)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif '-h' in sys.argv or '--help' in sys.argv:
        print("""Explain Parser — SQL 执行计划解析引擎

管道模式:
  cat plan.txt | python3 parser.py         # 彩色终端输出
  cat plan.txt | python3 parser.py --json  # JSON 输出

支持: Hive / MySQL / StarRocks / Doris / Spark SQL
""")
    else:
        text = sys.stdin.read()
        result = parse(text)
        print(result.get('color_output', json.dumps(result, ensure_ascii=False, indent=2)))
