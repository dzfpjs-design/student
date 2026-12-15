"""Read-time, child-scoped links between teaching, notebook and course evidence.

An authored equivalence is a whole label, never a chapter keyword, substring,
learner answer or model-suggested synonym. Separate the unknown quantity and
operand roles even when the same three nouns occur in the problem.
"""
from collections import defaultdict
from datetime import datetime, timezone
import json
import unicodedata

from .proactive_plan import authored_terms
from .teaching_context import _source


_LABELS = {
    ('四年级', '数学'): {
        '数量关系：速度时间路程': ('速度时间路程', '速度、时间和路程的关系', '路程、时间和速度的关系',
                             '速度、时间、路程的数量关系', '速度、时间、路程', '速度与时间、路程的关系'),
        '已知路程和时间求速度': ('根据路程和时间求速度', '用路程除以时间求速度', '速度=路程÷时间', '路程÷时间=速度'),
        '已知路程和速度求时间': ('根据路程和速度求时间', '用路程除以速度求时间', '时间=路程÷速度', '路程÷速度=时间'),
        '已知速度和时间求路程': ('根据速度和时间求路程', '速度×时间=路程', '路程=速度×时间'),
        '数量关系：单价数量总价': ('单价、数量和总价的关系', '单价数量总价', '单价、数量、总价的数量关系'),
        '除数是两位数的除法': ('除以两位数', '除数为两位数的除法', '两位数作除数的除法', '两位数做除数的除法'),
        '四则混合运算顺序': ('整数四则运算顺序', '四则混合运算的顺序', '混合运算的运算顺序', '四则运算的运算顺序'),
        '含括号的四则混合运算': ('带括号的四则混合运算', '有括号的四则混合运算'),
        '乘法分配律': ('乘法的分配律', '乘法对加法的分配律'),
    },
    ('四年级', '英语'): {
        '用英语询问物品数量并作答': ('用How many询问数量并回答', 'How many问答', '用英语询问数量并回答'),
        '喜欢与偏好表达': ('表达喜好', '用英语表达自己的喜好'),
    },
    ('初三', '数学'): {
        '根的判别式': ('一元二次方程根的判别式', '一元二次方程的判别式', '用判别式判断一元二次方程实根个数'),
        '一元二次方程公式法': ('一元二次方程求根公式', '公式法解一元二次方程', '用求根公式解一元二次方程'),
        '二次函数图像': ('二次函数的图象', '二次函数的图像', '二次函数图象'),
        '二次函数顶点': ('二次函数图象的顶点', '二次函数的顶点坐标', '二次函数顶点坐标'),
    },
    ('初三', '化学'): {
        '化学方程式配平': ('配平化学方程式', '化学方程式的配平'),
        '原子个数比': ('原子数目比', '原子数之比'),
    },
    ('初三', '物理'): {'速度计算': ('求物体的速度', '根据路程和时间求速度', '速度=路程÷时间')},
}


def _label(text):
    return ' '.join(unicodedata.normalize('NFKC', text).split())


class SkillIndex:
    """One projection's local crosswalk. Never reuse grants across reads."""

    def __init__(self, c, tables, child, subject, events, goals):
        grade = child['grade']
        self.scope = (grade, subject)
        self.labels = {}
        self.ids = defaultdict(set)
        self.versions = defaultdict(list)
        self.blocked = set()
        self.goals = defaultdict(set)
        self.representatives = {}
        for title, aliases in _LABELS.get(self.scope, {}).items():
            for alias in (title, *aliases):
                label = _label(alias)
                if self.labels.setdefault(label, _label(title)) != _label(title):
                    self.blocked.add(label)
        needed = {self.name(e.topic) for e in events}
        terms = authored_terms(*self.scope)
        curriculum = {self.name(title): key for title, key in terms.items()}
        goal_titles = {ident: title for title, ident in terms.items()}
        # Only the maintained formal starter nodes have a known crosswalk to
        # these course atoms. Another source with the same title is ambiguous.
        starters = {}
        if {'knowledge_node', 'knowledge_source'} <= tables:
            for row in c.execute("""SELECT * FROM knowledge_node WHERE track='school'
                    AND grade_band=? AND subject=? AND node_type IN ('skill','knowledge_point')
                    ORDER BY knowledge_node_id""", self.scope):
                name = self.name(row['title'])
                if name not in needed:
                    continue
                granted, version = _source(c, child, row, datetime.now(timezone.utc))
                if row['status'] != 'active' or not granted:
                    self.blocked.add(name)
                    continue
                ident = row['knowledge_node_id']
                goal_titles[ident] = row['title']
                self.ids[name].add(ident)
                self.versions[name].append(version)
                starters['starter:' + row['code']] = (row['title'], row['source_ref'], ident)
                if row['source_ref'] == 'hsc_original_v1' and name in curriculum:
                    self.representatives[curriculum[name]] = ident
        if 'kg_node' in tables:
            for row in c.execute("""SELECT * FROM kg_node WHERE node_type='knowledge_point'
                    AND json_valid(scope_json) AND json_extract(scope_json,'$.grade')=?
                    AND json_extract(scope_json,'$.subject')=? AND json_extract(scope_json,'$.track')='school'
                    ORDER BY node_id""", self.scope):
                name = self.name(row['title'])
                if name not in needed:
                    continue
                key, ident = row['canonical_key'], row['node_id']
                # Inventory assigns an ID to the project's *own* catalogue
                # labels even before graph resource alignments are reviewed.
                # Do not use those alignments or the graph's description.
                catalogue = terms.get(row['title']) == key and row['license_boundary'] == 'official_standard'
                authored = catalogue and row['review_status'] == 'unreviewed'
                if (row['status'] != 'active' or not (authored or row['review_status'] == 'approved')
                        or row['license_boundary'] not in ('official_standard', 'project_curated_local')
                        or json.loads(row['scope_json']).get('child_id') not in (None, child['child_id'])):
                    self.blocked.add(name)
                    continue
                if key.startswith('starter:'):
                    if key not in starters or starters[key][:2] != (row['title'], row['source_ref']):
                        self.blocked.add(name)
                        continue
                    self.representatives[ident] = starters[key][2]
                elif catalogue:
                    self.representatives[ident] = self.representatives.get(key, key)
                    goal_titles[ident] = row['title']
                self.ids[name].add(self.representatives.get(ident, ident))
                # Bootstrapping updates timestamps even when the alignment did
                # not change. Replaying an opened lesson must keep its turn.
                self.versions[name].append([key, ident, row['title'], row['version_label'], row['review_status'],
                                            row['scope_json'], row['source_ref'], row['license_boundary']])
        for event in events:
            if event.node:
                self.ids[self.name(event.topic)].add(self.representatives.get(event.node, event.node))
        for goal in goals:
            ident, title = goal['node_id'], goal['title']
            name = self.name(title)
            if name not in needed:
                continue
            self.goals[name].add(ident)
            if goal.get('cloud_eligible') is not True or goal_titles.get(ident) != title:
                self.blocked.add(name)

    def name(self, title):
        label = _label(title)
        return self.labels.get(label, label)

    def bind(self, event):
        name = self.name(event.topic)
        ids, goals = self.ids[name], self.goals[name]
        if name in self.blocked or len(ids) > 1:
            # Do not connect an unattributed observation through a homonym.
            return ('id', event.node) if event.node else ('unbound', event.ref), None, None
        ident = next(iter(ids), None)
        key = ('id', ident) if ident else ('topic', name)
        goal = next(iter(goals)) if len(goals) == 1 else None
        if ident and goal and self.representatives.get(goal, goal) != ident:
            goal = None
        revision = ['skill_binding_v1', self.scope, name, ident, self.versions[name]]
        return key, goal, revision
