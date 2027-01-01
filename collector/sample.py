"""Three synthetic rounds exercise the same parser, checks and persistent ledger."""
import time
from contextlib import closing

from .common import Failure, check_response
from .page import parse_page
from .watch import History, settings, stamp


def simulate():
    sources = settings([
        {'name': '宏观经济研究所 · 工作论文', 'url': 'https://macro.example.org/research'},
        {'name': '金融稳定中心 · 政策动态', 'url': 'https://policy.example.org/update', 'track': 'text'},
        {'name': '绿色金融研究院 · 出版物', 'url': 'https://climate.example.org/papers'},
        {'name': '人工智能研究室 · 最新研究', 'url': 'https://ai.example.org/research'}
    ])
    first = [
        '<a href="/1">家庭资产负债表与消费需求</a>',
        '<title>金融稳定评估日程</title><p>下次公布时间为 8 月 12 日。</p>',
        '<a href="/g1">绿色债券市场观察</a>',
        '<a href="/ai">人工智能与支付系统</a>'
    ]
    second = [first[0], '<title>金融稳定评估日程</title><p>下次公布时间为 8 月 14 日。</p>',
              429, '<title>Just a moment...</title>']
    third = ['<a href="/2">利率调整对小微企业融资的影响</a>' + first[0], second[1],
             '<a href="/g1">绿色债券市场观察（修订版）</a>', None]
    end = int(time.time())
    with closing(History(':memory:')) as history:
        for i, batch in enumerate((first, second, third)):
            for src, body in zip(sources, batch):
                if body is None:
                    continue  # The challenged source remains suspended.
                try:
                    if body == 429:
                        check_response(429, {'Retry-After': '1800'}, '')
                    headers = {'cf-mitigated': 'challenge'} if 'Just a moment' in body else {}
                    check_response(200, headers, body)
                    page = dict(status='ok', url=src['url'], **parse_page(body, src['url']))
                except Failure as exc:
                    page = dict(status=exc.kind, message=exc.detail, retry_after_seconds=exc.retry_after or 0)
                history.record(src, page, end - (2 - i) * 1800)
        return history.report(sources, end, demo=True)


# Synthetic institutions and publications. Each pair is minutes ago and a title.
# Text sources have one change, with the old and new passages in _PASSAGES.
_CATALOG = [
    ('prices', '宏观经济', '澜屿宏观所', '工作论文',
     (4, '服务价格黏性如何影响降息向家庭消费的传导'), (4027, '能源成本回落与核心通胀的分化')),
    ('survey', '宏观经济', '澜屿宏观所', '预期调查',
     (823, '家庭通胀预期调查的样本调整说明')),
    ('jobs', '宏观经济', '栖湾经济院', '劳动力市场',
     (311, '职位空缺下降为何没有带来失业率同步上升'), (7364, '跨地区就业流动与工资趋同')),
    ('fiscal', '宏观经济', '栖湾经济院', '财政研究',
     (2036, '地方债务期限结构与公共投资周期'), (13880, '税收抵免对耐用品消费的影响')),
    ('trade', '宏观经济', '沐川贸易所', '贸易观察',
     (638, '海运费波动向进口价格的传导时滞'), (9904, '汇率风险与出口企业的计价货币选择')),
    ('supply', '宏观经济', '沐川贸易所', '供应链研究',
     (3514, '中间品库存能否缓冲航线中断的冲击'), (12120, '供应商集中度与制造业复苏速度')),

    ('credit', '金融', '澄湾金融院', '银行研究',
     (82, '存款定期化对中小银行信贷投放的影响'), (5826, '浮动利率贷款重定价与银行净息差')),
    ('stress', '金融', '澄湾金融院', '压力测试',
     (13, '银行流动性压力测试情景参数更新')),
    ('payment', '金融', '砚桥支付所', '跨境支付',
     (1290, '跨时区清算安排与日间流动性需求'), (7644, '小额汇款费用的区域差异')),
    ('retail', '金融', '砚桥支付所', '零售金融',
     (1711, '即时支付普及后商户营运资金如何变化'), (11191, '线下零售交易中的现金使用差异')),
    ('funds', '金融', '汐洲市场所', '非银金融',
     (476, '开放式基金赎回压力与债券市场深度'), (10333, '货币市场基金的流动性储备')),
    ('bond', '金融', '汐洲市场所', '固定收益',
     (2360, '国债发行期限对收益率曲线的影响'), (6322, '公司债做市商库存调整与信用利差')),

    ('climate', '可持续金融', '杉浦气候院', '气候风险',
     (36, '洪涝风险与沿海住房贷款的抵押品折价'), (8448, '极端高温对小微企业偿债能力的影响')),
    ('scenario', '可持续金融', '杉浦气候院', '情景分析',
     (2608, '气候情景数据库的区域覆盖范围调整')),
    ('green', '可持续金融', '兰礁金融所', '绿色债券',
     (170, '绿色债券募集资金用途披露与发行成本'), (4569, '外部认证能否降低绿色债券的信息不对称')),
    ('nature', '可持续金融', '兰礁金融所', '自然金融',
     (3936, '流域水资源约束与农业信贷风险'), (10823, '生物多样性保护项目的融资期限错配')),
    ('power', '可持续金融', '雪沅能源院', '能源投资',
     (1401, '现货电价波动与储能项目融资成本'), (9631, '电网扩建的长期资本需求')),
    ('transition', '可持续金融', '雪沅能源院', '转型金融',
     (2147, '高排放行业转型贷款的绩效指标设计'), (11873, '碳价预期与工业设备更新投资')),

    ('models', '人工智能', '禾序智能院', '模型评测',
     (29, '大模型解读货币政策声明时的语义偏差'), (4691, '多语种研究摘要的事实一致性评估')),
    ('work', '人工智能', '禾序智能院', '生产率研究',
     (248, '生成式人工智能对初级分析师工作效率的影响'), (13411, '自动化工具的采用与岗位技能需求')),
    ('audit', '人工智能', '云渡算法所', '算法治理',
     (358, '信贷决策模型的公平性评估与人工复核'), (7083, '金融机构外包模型的审计边界')),
    ('safety', '人工智能', '云渡算法所', '风险评估',
     (1036, '金融问答模型的引用核验标准修订')),
    ('compute', '人工智能', '知汀数据院', '算力经济',
     (2958, '算力租赁价格下降如何影响企业研发投入'), (8842, '数据中心选址与区域用电负荷')),
    ('data', '人工智能', '知汀数据院', '数据治理',
     (1599, '合成交易数据在反欺诈模型训练中的适用性'), (12609, '金融文本脱敏对实体识别精度的影响')),
]

_PASSAGES = {
    'survey': ('调查对象为城市家庭。', '调查对象扩大至城乡家庭，并单列首次受访者。'),
    'stress': ('流动性压力情景覆盖连续 5 个交易日。', '流动性压力情景延长至 10 个交易日，新增日间资金缺口指标。'),
    'scenario': ('按国家公布年度温度变化。', '新增沿海地区的季度降水和洪涝风险指标。'),
    'safety': ('抽查回答中的数字。', '逐条核对数字、计量单位和引用原文的发布日期。'),
}
_OLD_TITLES = {
    'climate': '洪涝风险与住房贷款',
    'payment': '跨时区清算的流动性需求',
    'supply': '库存与供应链中断',
    'audit': '信贷决策模型的公平性评估',
}
# Synthetic browser sessions illustrate waiting, suspended, and resumed checks.
_SESSIONS = {'models', 'trade', 'credit'}
_PAUSED = {
    'trade': (19, 'blocked', '验证窗口已关闭，尚未完成验证。自动检查已暂停。'),
    'bond': (134, 'blocked', '站点拒绝自动访问，请核实访问权限。'),
    'models': (1, 'verification', '浏览器窗口已打开，请在该窗口完成站点验证。'),
    'retail': (22, 'limited', '站点限流，请等待一小时后再次检查。'),
}
_RECOVERIES = {
    'credit': (79, 49, '站点要求重新验证，自动检查已暂停。'),
    'green': (3340, 3280, '站点暂时不可用。'),
    'jobs': (6109, 6049, '网络连接中断。'),
    'data': (9873, 9783, '目标栏目未出现。'),
}


def showcase() -> dict:
    """Standalone offline sample, independent of configured URLs and local history."""
    now = int(time.time())
    sources, events = [], []

    def ago(minutes):
        return stamp(now - minutes * 60)

    for index, (key, category, institution, section, *items) in enumerate(_CATALOG):
        name = f'{institution} · {section}'
        url = f'https://{key}.example.org/research'
        labels = dict(institution=institution, category=category)
        text = key in _PASSAGES
        checked = min(items[0][0], 1 + (index * 7) % 29)
        row = dict(**labels, name=name, url=url, status='ok', track='text' if text else 'links',
                   count=len(_PASSAGES[key][1]) if text else len(items), sample=[], failures=0,
                   message='', last_checked=ago(checked), last_success=ago(checked),
                   next_check=ago(checked - 30), session=key in _SESSIONS)
        sources.append(row)

        def event(minutes, kind, title, target=url, **extra):
            events.append(dict(**labels, source=name, at=ago(minutes), kind=kind,
                               title=title, url=target, **extra))

        if key in _RECOVERIES:
            failed, restored, message = _RECOVERIES[key]
            event(failed, 'unavailable', message)
            event(restored, 'recovered', '验证已完成，自动监测已恢复。' if row['session'] else '已恢复读取')
        if key in _PAUSED:
            failed, status, message = _PAUSED[key]
            event(failed, 'verification' if status == 'verification' else 'unavailable', message)
            row.update(status=status, message=message, failures=1, last_checked=ago(failed),
                       last_success=ago(min(failed + 30, items[0][0])),
                       next_check=ago(failed - 60) if status == 'limited' else None)
        for position, (minutes, title) in enumerate(items):
            target = url if text else f'{url}/{position + 1}'
            if text:
                before, after = _PASSAGES[key]
                event(minutes, 'changed', title, before=before, after=after)
                row['sample'].append(dict(url=url, title=after))
                continue
            row['sample'].append(dict(url=target, title=title))
            if position == 0 and key in _OLD_TITLES:
                event(minutes, 'retitled', title, target, before=_OLD_TITLES[key], after=title)
            else:
                event(minutes, 'added', title, target)

    events.sort(key=lambda entry: entry['at'], reverse=True)
    for number, entry in enumerate(reversed(events), 1):
        entry['id'] = number
    return dict(demo=True, generated_at=stamp(now), sources=sources,
                total_events=len(events), events=events)
