"""Company policy text is evidence for procedures, not private/live fact values."""
import re


def requires_unavailable_fact(query: str) -> bool:
    policy = re.search(r'流程|规范|制度|规定|政策|审批|如何|怎么|共享|保管|保护|管理(?!员)|核算', query)
    if policy:
        return False
    private = re.search(r'密码|验证码|令牌|家庭住址|私人.*(?:手机|地址)|个人.*(?:号码|余额)', query)
    live_value = (re.search(r'利润|营收|营业收入|余额|销售额', query)
                  and re.search(r'多少|具体|数值|金额', query))
    return bool(private or live_value)
