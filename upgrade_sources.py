"""Preview or apply targeted corrections to an existing local catalog."""
import argparse
from pathlib import Path
import sys

from collector.catalog import Catalog, _serialize, normalize


# A deployment may have replaced the bundled sources.json with its own file.
CONFIG = Path(__file__).with_name('sources.json')
ANTHROPIC = 'article a[href*="/research/"]:not([href*="/team/"]), article a[href*="/news/"]'
NII = 'a[href*="/en/news/"]:not([href$="/news/"]), a[href*="/en/20"], article h2 a[href]'
WDS = ('https://search.worldbank.org/api/v2/wds?format=json&rows=15'
       '&docty=Policy%20Research%20Working%20Paper&srt=docdt&order=desc')


def imf_summaries(code, ref, series):
    selector = ', '.join(f'a[href*="/{name}/{issues}/"]'
                         for name in (series, series.upper(), series.title()) for issues in ('issues', 'Issues'))
    return (code, ref, 'https://www.imf.org/en/publications/' + series, selector,
            dict(item_selector='article > ul > li', summary_selector=':scope > ul > li:contains("Summary:")'))


ECL = dict(item_selector='.ecl-content-block', summary_selector='.ecl-content-block__description')
ECB = dict(item_selector='main .teasers .lower .container', summary_selector='.box:nth-child(-n+2) .content-box p')
FATF = '.cmp-teaser__title a[href*="/publications/"][href*=".html"]'
PATCHES = (
    ('S07', 'src_ba7baebaaa8437426efab3fc', 'https://www.anthropic.com/research/team/economics',
     ANTHROPIC, {'selector': ANTHROPIC + ', article a[href*="/institute/"]'}),
    ('S07', 'src_ba7baebaaa8437426efab3fc', 'https://www.anthropic.com/research/team/economics',
     ANTHROPIC + ', article a[href*="/institute/"]',
     {'wait_for': 'article h3 a[href*="/research/"]:not([href*="/team/"])'}),
    imf_summaries('S08', 'src_f3f277f9353d37d569425bc1', 'weo'),
    imf_summaries('S09', 'src_d9d73d35bac185bfe9888459', 'gfsr'),
    ('S15', 'src_199b2908d9d97023c48aaaf3', 'https://ec.europa.eu/eurostat/web/main/news/euro-indicators',
     '.result-head a[href*="/eurostat/product?code="], a[href*="/eurostat/web/products-euro-indicators/"]',
     ECL),
    ('S17', 'src_32835bd88bd591d2f4908550',
     'https://economy-finance.ec.europa.eu/economic-forecast-and-surveys/economic-forecasts_en',
     'a[href*="/economic-forecasts/"][href*="forecast"], a[href*="/economic-forecast-"][href*="202"]',
     ECL),
    ('S18', 'src_bf9ff3472cf83389ec36bf32', 'https://www.ecb.europa.eu/press/projections/html/index.en.html',
     '.carousel a[href*="/projections/html/ecb."]', ECB),
    ('S19', 'src_cbf9133567467e4f4d4004b7', 'https://www.ecb.europa.eu/press/financial-stability-publications/fsr/html/index.en.html',
     '.carousel a[href*="/fsr/html/ecb.fsr"]', ECB),
    ('S28', 'src_3209d58d0569ce7c9aec7e0e', 'https://llmc.nii.ac.jp/en/',
     NII, {'selector': 'article.top_news_item a[href], ' + NII}),
    ('S29', 'src_a5d02dd2edf495acf894493a', 'https://epoch.ai/data-insights',
     'a[href*="/data-insights/"]:not([href$="/data-insights/"])',
     {'item_selector': '.card', 'summary_selector': '.card-content .label-base > p'}),
    ('S32', 'src_335bb41c04da4ab9fa1c0758',
     'https://digital-strategy.ec.europa.eu/en/policies/european-approach-artificial-intelligence',
     'main .ecl-content-block a[href*="/en/news/"], main .ecl-content-block a[href*="/en/library/"]',
     ECL),
    ('S33', 'src_65a34b56b1d4f7831ad8eaa7', 'https://oecd.ai/en/wonk',
     'a[href*="/wonk/"]:not([href$="/wonk/"]):not([href*="/category/"]):not([href*="/author/"])',
     dict(item_selector='.card--post', summary_selector='.excerpt')),
    ('S52', 'src_c096ee98c17c7f861c5f171a', WDS, None, {'url': WDS.replace('/v2/', '/v3/')}),
    ('S55', 'src_35f1f43cba5463d68a0baa6f', 'https://www.adb.org/publications/latest',
     "h4 a[href*='/publications/']",
     dict(item_selector='li', summary_selector='h4 + p.mb-2')),
    ('S84', 'src_37455f88e5f3358bc9c03455', 'https://www.fatf-gafi.org/en/topics/virtual-assets.html',
     'main a[href*="/publications/"][href*=".html"], a[href*="/publications/"][href*="virtual"]',
     dict(selector=FATF)),
    ('S84', 'src_37455f88e5f3358bc9c03455', 'https://www.fatf-gafi.org/en/topics/virtual-assets.html',
     FATF, dict(item_selector='.cmp-teaser__content', summary_selector='.cmp-teaser__description')),
    # Pre-fill the HTML body field only. Following links remains opt-in.
    ('S02', 'src_92603cb5b7d49db7b284b72d', 'https://www.stats.gov.cn/sj/zxfb/',
     '.list-content a[href*="t20"][href*="_"][href$=".html"], .list-content a[href*="t20"][href*="_"][href$=".htm"]',
     dict(detail_selector='.txt-content')),
    ('S18', 'src_bf9ff3472cf83389ec36bf32', 'https://www.ecb.europa.eu/press/projections/html/index.en.html',
     '.carousel a[href*="/projections/html/ecb."]',
     dict(detail_selector='main > .section')),
    ('S19', 'src_cbf9133567467e4f4d4004b7', 'https://www.ecb.europa.eu/press/financial-stability-publications/fsr/html/index.en.html',
     '.carousel a[href*="/fsr/html/ecb.fsr"]',
     dict(detail_selector='main > .section')),
    ('S28', 'src_3209d58d0569ce7c9aec7e0e', 'https://llmc.nii.ac.jp/en/',
     'article.top_news_item a[href], ' + NII,
     dict(detail_selector='main .llmc-news-single__body')),
    ('S31', 'src_96a81d373f971089a1028b7e', 'https://news.skhynix.com/en/',
     'main .content-title a[href*="/en/"], main article.item > a[href*="/en/"]',
     dict(detail_selector='article .post-contents')),
    ('S48', 'src_e1b6a13344bc30d1bfd5bdbc', 'https://cepr.org/voxeu',
     "a[href*='/voxeu/columns/']:not([class*='image-wrapper']), a[href*='/voxeu/column/']:not([class*='image-wrapper'])",
     dict(detail_selector='main .c-text-block__inner')),
    ('S87', 'src_d84381ae5fbdb2375d9f6ca5', 'https://www.cf40.org.cn/',
     'a[href*="/article/"], a[href*="/detail/"], a[href*="/research/"], a[href*="/news_detail/"]',
     dict(detail_selector='article > p')),
)
IMF = dict(source_id='src_b9de582c6c0c5f7a5cf5874a',
           name='S93 · IMF · 首页旗舰报告（世界经济展望、全球金融稳定报告、财政监测）',
           url='https://www.imf.org/en/home', enabled=True, interval_minutes=360,
           institution='国际货币基金组织', category='宏观经济', track='links', mode='auto',
           selector=', '.join(f'a[href*="/{series}/{issues}/"]'
                              for series in ('weo', 'WEO', 'gfsr', 'GFSR', 'fm', 'FM')
                              for issues in ('issues', 'Issues')), min_links=1)


def upgrade(catalog, *, add_imf=False, apply=False):
    version, rows = catalog.version, catalog.rows
    existing = {row['source_id']: row for row in rows}
    changes = []
    for code, ref, url, selector, patch in PATCHES:
        row = existing.get(ref)
        if (not row or row.get('track') != 'links' or row.get('url') != url
                or row.get('selector') != selector or row.get('link_contains')):
            continue
        if 'url' in patch and any(other.get('url') == patch['url'] for other in rows):
            continue
        if 'detail_selector' in patch and (row.get('detail_selector') or row.get('fulltext')):
            continue
        if 'summary_selector' in patch and row.get('summary_selector'):
            continue
        if 'wait_for' in patch and (row.get('wait_for') or row.get('wait_seconds')
                                    or row.get('mode') == 'static'):
            continue
        if code == 'S84' and 'selector' in patch and row.get('summary_selector') and (
                row.get('item_selector'), row['summary_selector']) != (
                '.cmp-teaser__content', '.cmp-teaser__description'):
            continue
        row.update(patch)
        if code not in changes:
            changes.append(code)
    if add_imf and not any(row.get(key) == IMF[key] for row in rows
                           for key in ('source_id', 'name', 'url')):
        rows.append(IMF.copy())
        changes.append('S93')
    if changes:
        if apply:
            catalog._commit(rows, version)
        else:
            _serialize(normalize(rows))
    return changes


def main(argv=None):
    parser = argparse.ArgumentParser(description='仅升级仍使用旧版默认规则的信源', allow_abbrev=False)
    parser.add_argument('--config', type=Path, default=CONFIG, help='已有信源配置文件')
    parser.add_argument('--add-imf', action='store_true', help='同时新增并启用 S93 IMF 首页旗舰报告')
    parser.add_argument('--apply', action='store_true', help='保存更改并备份原文件，默认只预览')
    args = parser.parse_args(argv)
    try:
        changes = upgrade(Catalog(args.config), add_imf=args.add_imf, apply=args.apply)
    except ValueError as exc:
        print(f'无法升级信源。{exc}', file=sys.stderr)
        return 1
    if not changes:
        print('没有符合条件的更改，配置和备份均未写入。')
    elif args.apply:
        print('已更新 ' + '、'.join(changes) + '。原文件已备份到同目录下的同名 .bak 文件。')
    else:
        print('预览将更新 ' + '、'.join(changes) + '。尚未写入，请停止管理服务后加 --apply 保存。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
