import requests
import gspread
import os
import time
import json
from datetime import datetime, timedelta
from dotenv import load_dotenv
from google.oauth2.service_account import Credentials

# 加载.env
load_dotenv()

# 配置
REQUEST_TIMEOUT = 30
MAX_RETRIES = 3
RETRY_DELAY = 2

def make_request_with_retry(url, params=None, method='GET', json_data=None, retries=MAX_RETRIES):
    for attempt in range(retries):
        try:
            if method == 'GET':
                response = requests.get(url, params=params, timeout=REQUEST_TIMEOUT)
            elif method == 'POST':
                response = requests.post(url, json=json_data, headers={"Content-Type": "application/json"}, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.RequestException as e:
            print(f"⚠️  请求错误: {e} (尝试 {attempt + 1}/{retries})")
        if attempt < retries - 1:
            time.sleep(RETRY_DELAY)
    return None

def safe_float_convert(value, default=0.0):
    if value is None: return default
    try: return float(value)
    except (ValueError, TypeError): return default

# --- 格式化工具 ---
def format_outcomes(outcomes):
    try:
        if isinstance(outcomes, str): outcomes = json.loads(outcomes)
        if isinstance(outcomes, list): return f"[{', '.join(str(item) for item in outcomes)}]"
    except: pass
    return str(outcomes)

def format_prices(prices):
    try:
        if isinstance(prices, str): prices = json.loads(prices)
        if isinstance(prices, list):
            formatted = [f"{float(p):.4f}" if p else "0.0000" for p in prices]
            return f"[{', '.join(formatted)}]"
    except: pass
    return str(prices)

def format_token_ids(token_ids):
    try:
        if isinstance(token_ids, str): token_ids = json.loads(token_ids)
        if isinstance(token_ids, list): return f"[{', '.join(str(t) for t in token_ids)}]"
    except: pass
    return str(token_ids)

# --- 核心解析逻辑 ---
def parse_market_info(event_title, event_id, market):
    """
    解析单个 market 对象。
    已更新：增加 conditionId 字段提取
    """
    volume_24hr = safe_float_convert(market.get('volume24hr', 0))
    
    market_info = {
        'event_id': event_id,
        'event_title': event_title,               # 例如: Bitcoin above ___ on December 2?
        'market_slug': market.get('slug', ''),    # 例如: bitcoin-above-80k-on-december-2
        'condition_id': market.get('conditionId', ''), # 【新增】提取 Condition ID
        'market_question': market.get('question', ''), # 例如: Will Bitcoin be above $80k...?
        'volume_24hr': volume_24hr,
        'outcomes': market.get('outcomes', []),
        'outcome_prices': market.get('outcomePrices', []),
        'clob_token_ids': market.get('clobTokenIds', []),
        'prices_info': '暂无数据',
        'target_token_id': None 
    }
    
    # 解析高价侧 Token ID
    try:
        prices_raw = market_info['outcome_prices']
        tokens_raw = market_info['clob_token_ids']
        if isinstance(prices_raw, str): prices_raw = json.loads(prices_raw)
        if isinstance(tokens_raw, str): tokens_raw = json.loads(tokens_raw)
        
        prices_float = [safe_float_convert(p) for p in prices_raw]
        
        if prices_float and tokens_raw:
            max_price = max(prices_float)
            max_index = prices_float.index(max_price)
            if max_index < len(tokens_raw):
                market_info['target_token_id'] = str(tokens_raw[max_index])
    except:
        pass
        
    return market_info

def fetch_events_by_slug(target_slug):
    """
    根据 Slug 直接向 API 请求特定的 Event
    """
    url = "https://gamma-api.polymarket.com/events"
    querystring = {"slug": target_slug}
    
    print(f"   -> 请求 API, slug: {target_slug}")
    data = make_request_with_retry(url, params=querystring, method='GET')
    
    found_markets = []
    
    if data and isinstance(data, list) and len(data) > 0:
        # API 返回的是一个列表，包含匹配的事件
        event = data[0] 
        event_title = event.get('title', '')
        event_id = event.get('id', '')
        raw_markets = event.get('markets', [])
        
        print(f"   ✅ 找到事件: {event_title}")
        print(f"   📦 包含 {len(raw_markets)} 个子市场")
        
        for m in raw_markets:
            # 解析该事件下的每一个子市场
            parsed = parse_market_info(event_title, event_id, m)
            found_markets.append(parsed)
    else:
        print(f"   ❌ 未找到 slug 为 {target_slug} 的事件")
        
    return found_markets

def get_specific_bitcoin_markets():
    """
    1. 生成今天和明天的 Slug
    2. 调用 fetch_events_by_slug 获取数据
    """
    all_btc_markets = []
    
    now = datetime.now()
    tomorrow = now + timedelta(days=1)
    
    # 构造 Slug: bitcoin-above-on-month-day
    # .lower() 确保月份是小写 (december)
    slug_today = f"bitcoin-above-on-{now.strftime('%B').lower()}-{now.day}"
    slug_tomorrow = f"bitcoin-above-on-{tomorrow.strftime('%B').lower()}-{tomorrow.day}"
    
    print(f"\n🔍 [特定事件] 正在通过 Slug 查找 Bitcoin Daily:")
    
    # 获取今天的
    markets_today = fetch_events_by_slug(slug_today)
    all_btc_markets.extend(markets_today)
    
    # 获取明天的 (防止时区差异导致错过新出的)
    markets_tomorrow = fetch_events_by_slug(slug_tomorrow)
    all_btc_markets.extend(markets_tomorrow)
    
    print(f"✅ 共提取 {len(all_btc_markets)} 个 Bitcoin 特定市场")
    return all_btc_markets

def get_high_volume_markets():
    """获取 > 40万美金 的高量市场"""
    base_url = "https://gamma-api.polymarket.com/events"
    high_volume_markets = []
    
    params = {
        'order': 'id', 'ascending': 'false', 'closed': 'false', 'limit': 50, 'offset': 0
    }
    
    has_more = True
    page_count = 0
    
    while has_more:
        page_count += 1
        print(f"\n📄 [高量扫描] 第 {page_count} 页...")
        data = make_request_with_retry(base_url, params=params, method='GET')
        if not data: break
            
        print(f"本页事件数: {len(data)}")
        for event in data:
            event_title = event.get('title', '')
            event_id = event.get('id', '')
            markets = event.get('markets', [])
            
            for market in markets:
                volume_24hr = safe_float_convert(market.get('volume24hr', 0))
                if volume_24hr >= 400000:
                    parsed = parse_market_info(event_title, event_id, market)
                    high_volume_markets.append(parsed)
                    print(f"✅ 高量市场: {market.get('question', '')[:30]}... (${volume_24hr:,.0f})")
        
        if len(data) < params['limit']: has_more = False
        else: params['offset'] += params['limit']
        time.sleep(1)
    
    return high_volume_markets

def fetch_and_enrich_market_prices(markets):
    if not markets: return markets
    print(f"\n=== 获取 {len(markets)} 个市场的买卖单价 ===")
    url = "https://clob.polymarket.com/prices"
    all_prices_cache = {} 
    payload_list = []
    
    tokens_to_query = [m['target_token_id'] for m in markets if m.get('target_token_id')]
    if not tokens_to_query: return markets

    # 去重 Token ID，避免重复请求
    tokens_to_query = list(set(tokens_to_query))

    for tid in tokens_to_query:
        payload_list.append({"token_id": tid, "side": "BUY"})
        payload_list.append({"token_id": tid, "side": "SELL"})

    BATCH_SIZE = 50 
    for i in range(0, len(payload_list), BATCH_SIZE):
        batch_payload = payload_list[i : i + BATCH_SIZE]
        response_data = make_request_with_retry(url, json_data=batch_payload, method='POST')
        if response_data and isinstance(response_data, dict):
            all_prices_cache.update(response_data)
        time.sleep(0.5)

    for market in markets:
        tid = market.get('target_token_id')
        if tid and tid in all_prices_cache:
            price_data = all_prices_cache[tid]
            bid = price_data.get('BUY', None)
            ask = price_data.get('SELL', None)
            bid_str = f"{float(bid):.4f}" if bid else "空"
            ask_str = f"{float(ask):.4f}" if ask else "空"
            market['prices_info'] = f"Bid: {bid_str} | Ask: {ask_str}"
            
    return markets

def setup_google_sheets(credentials_file, spreadsheet_url, sheet_name):
    try:
        scope = ['https://www.googleapis.com/auth/spreadsheets']
        creds = Credentials.from_service_account_file(credentials_file, scopes=scope)
        client = gspread.authorize(creds)
        spreadsheet = client.open_by_url(spreadsheet_url)
        try: worksheet = spreadsheet.worksheet(sheet_name)
        except: worksheet = spreadsheet.add_worksheet(title=sheet_name, rows="1000", cols="20")
        return worksheet
    except Exception as e:
        print(f"Sheets错误: {e}")
        return None

def update_google_sheets(worksheet, markets_data):
    # 修改后的表头顺序，确保最后三列符合你的要求
    headers = [
        '事件ID', 
        '事件标题', 
        'Slug', 
        'Condition ID', 
        'volume24hr', 
        '结果选项', 
        '结果价格', 
        'Clob Token IDs', 
        '高价侧Clob Token ID',      # <--- 要求位置 1
        '市场问题',                 # <--- 要求位置 2
        '高价侧Max Bid和Min Ask'    # <--- 要求位置 3
    ]
    
    if not markets_data:
        worksheet.clear()
        worksheet.update([headers])
        return
    
    rows = [headers]
    for market in markets_data:
        # 对应表头的顺序填充数据
        row = [
            market['event_id'], 
            market['event_title'], 
            market['market_slug'],
            market.get('condition_id', ''),
            market['volume_24hr'],  # 修正：之前这里放的是question，现在对应volume24hr
            format_outcomes(market['outcomes']),
            format_prices(market['outcome_prices']),
            format_token_ids(market['clob_token_ids']),
            # 下面是你要调整顺序的三列
            market.get('target_token_id', '未找到'),   # 对应：高价侧Clob Token ID
            market['market_question'],                 # 对应：市场问题
            market.get('prices_info', '获取失败')      # 对应：高价侧Max Bid和Min Ask
        ]
        rows.append(row)
    
    worksheet.clear()
    worksheet.update(rows)
    print(f"表格更新成功: {len(markets_data)} 行")

def find_credentials_file():
    possible_patterns = ['credentials.json', 'credential.json', 'google-auth.json', 'service-account.json']
    for file_name in possible_patterns:
        if os.path.exists(file_name): return file_name
    json_files = [f for f in os.listdir('.') if f.endswith('.json')]
    if json_files: return json_files[0]
    return None

def main():
    try:
        print("=== Polymarket 监控: 高交易量 + Bitcoin Daily (含 ConditionID) ===")
        SPREADSHEET_URL = os.getenv('SPREADSHEET_URL')
        TARGET_SHEET_NAME = "大于40"
        
        if not SPREADSHEET_URL:
            print("请设置 SPREADSHEET_URL")
            return
        
        credentials_file = find_credentials_file()
        if not credentials_file: return
        
        # 1. 精确获取 Bitcoin 事件 (使用 slug 直连)
        btc_markets = get_specific_bitcoin_markets()
        
        # 2. 获取高交易量市场
        high_vol_markets = get_high_volume_markets()
        
        # 3. 合并
        # 使用字典去重，key = market_slug (这是子市场的唯一标识)
        merged_map = {}
        
        # 先放 Bitcoin 的
        for m in btc_markets: 
            merged_map[m['market_slug']] = m
            
        # 再放高交易量的 (如果已存在则忽略，保留Bitcoin的那份)
        for m in high_vol_markets:
            if m['market_slug'] not in merged_map:
                merged_map[m['market_slug']] = m
        
        final_list = list(merged_map.values())
        
        # 排序：交易量从大到小
        final_list.sort(key=lambda x: x['volume_24hr'], reverse=True)
        
        print(f"\n📊 汇总: Bitcoin特定 {len(btc_markets)} + 高交易量 {len(high_vol_markets)} -> 去重后 {len(final_list)}")
        
        # 4. 获取价格
        if final_list:
            final_list = fetch_and_enrich_market_prices(final_list)
        
        # 5. 上传
        worksheet = setup_google_sheets(credentials_file, SPREADSHEET_URL, TARGET_SHEET_NAME)
        if worksheet: update_google_sheets(worksheet, final_list)
        print("🎉 完成")
            
    except Exception as e:
        print(f"程序异常: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()