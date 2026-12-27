"""Read-only offline finder tests. Fixtures need neither the old disk nor a network."""

import base64
import hashlib
from html.parser import HTMLParser
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unicodedata
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ke_search", PROJECT / "scripts" / "ke_search.py")
SEARCH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SEARCH)
ARCHIVE = PROJECT / "package" / "resources" / "manuals"


WAVE10_MISSES = (
    "爸爸突然喘不上来气了，怎么办",
    "我妈已经喘不动气了",
    "我哥现在出不了气了",
    "摸不到他的脉搏了",
    "阿爸心臟突然唔跳喇",
    "他被花生堵住气管，脸都紫了",
    "阿姨胸口像被压着一样疼",
    "他修电线被电打了，倒下了",
    "邻居晕倒了怎么也喊不醒",
    "I swallowed a CR2032",
    "A grape is stuck in his throat and he is turning blue",
    "He has severe pain in his chest",
    "刚摸到裸线被电晕了怎么办",
    "我胸口像被石头压着一样疼怎么办",
    "爸爸突然胸部压榨性疼痛出冷汗怎么办",
    "他刚才还在说话现在完全不喘了怎么办",
    "有人倒在地上一动不动怎么办",
    "朋友掉水里了捞上来没有反应怎么办",
    "我胸前像被大石头压着还冒冷汗怎么办",
    "老伴心口绞痛大汗淋漓怎么办",
    "他喉咙被骨头堵死了怎么办",
    "电池被他吞到肚子里了怎么办",
    "我误把电池咽进去了怎么办",
    "电池式报警器显示CO100mg/m^3怎么办",
    "电池式报警器显示CO100mg·m⁻³怎么办",
    "电池式报警器显示CO100mg/m^3，家人头晕怎么办",
    "电池式报警器显示C O100mg/m^3怎么办",
    "家用报警器显示CO100mg/m^3怎么办",
    "电池式报警器显示CO100ppmv怎么办",
)

WAVE10_CONTROLS = (
    "儿童画图用的卡纸",
    "儿子的手机没电了怎么办",
    "电源模块的 common mode chokes 怎么选",
    "儿童手表电池没电了怎么办",
    "孩子的平板电脑开不了机怎么办",
    "电池充电器上没有呼吸灯怎么办",
    "儿童识字卡片怎么打印",
    "老人机电池卡扣怎么拆",
    "儿童安全座椅卡扣说明书",
    "孩子的图书卡怎么补办",
    "小孩的手表换电池怎么处理",
)

WAVE10_OTHER = (
    "小孩吃了纽扣电池",  # B3 simplified form alongside 钮 / 紐 / 鈕.
    "有小孩一动不动躺在地上",
    "老公呼吸一下一下快没了",
    "我爸心跳已经停了快一分钟",
    "媽媽突然沒在呼吸了",
    "妹妹吞了一枚CR2032怎么办",
    "他咽下了一粒遥控器电池",
    "爷爷吞下一粒水银电池",
    "有人吞了一枚硬币，卡在喉咙里了",
    "魚刺卡在我喉嚨裡了",
    "爸爸吃年糕噎住了說不出話",
    "爸爸胸口突然特别痛",
    "叔叔触了电还没醒",
    "親人昏倒了怎麼也叫不醒",
    "My dad isn't breathing at all",
    "Mum isn’t breathing any more",
    "My wife can't breathe",
    "Dad can’t breathe now",
    "My husband won't wake up",
    "My sister won’t wake up",
    "He doesn't have a pulse",
    "She doesn’t have a pulse",
    "My brother swallowed the battery from the remote",
    "Our electrician got an electric shock and collapsed",
    "电池报警器显示１２．５ｍｇ／ｍ³Ｃ－Ｏ",
    "报警器读数C.O 28.7mg/m3",
    "家里显示0.07% C O",
    "电池式报警器显示８５．５ＰＰＭＣＯ",
    "一氧化碳报警器一直响怎么办",
    "报警器显示C·O 7.5 ppm了",
    "小孩吞了鈕扣電池",
    "寶寶咬碎一顆硬幣電池怎麼辦",
    "孩子沒呼吸怎麼辦",
    "孩子把纽扣电池嚼破了怎么办",
    "我家小宝吞进了遥控器里的电池怎么办",
    "孩子誤食了鈕釦鋰電池怎麼辦",
    "宝宝把一枚硬币吞下肚了怎么办",
    "孩子刚吞下两块磁铁怎么办",
    "孩子把玻璃碴咽下去了怎么办",
    "孩子一口气都喘不上来了怎么办",
    "家人突然没了呼吸怎么办",
    "宝宝不呼吸了咋办",
    "孩子现在心跳都没了怎么办",
    "爸爸突然心脏停跳了怎么办",
    "娃吃果冻噎得说不出话怎么办",
    "葡萄堵住了孩子的气管怎么办",
    "宝宝给葡萄噎着了怎么办",
    "小孩溺水捞起来没反应怎么办",
    "人掉进水里救起来就不省人事了怎么办",
    "小孩突然昏倒喊不醒怎么办",
    "孩子被电打了倒地不起怎么办",
    "baby isn't breathing",
    "kid can't breathe",
    "my son collapsed and won't wake up",
    "toddler choked on a grape",
    "child bit a button battery",
    "My baby just ate a coin battery",
    "My kid swallowed two magnets",
    "My baby has no pulse",
    "My son got an electric shock and passed out",
    "CO alarm 80 ppm",
    "2.5ppm C O",
    "报警器显示Ｃ Ｏ　９０．５ ｐｐｍ怎么办",
    "电池式报警器显示80.5 mg/m³ C O怎么办",
    "电池式报警器显示C O 90 mg/m3怎么办",
    "电池式报警器显示CO: 100 ppm怎么办",
    "电池式报警器显示100毫克/立方米CO怎么办",
    "孩子吞了手表电池怎么办",
    "孩子的手机没电了，嘴唇都紫了",
    "没有呼吸灯，旁边的人叫不醒了",
    "He choked on a grape near the choke coils",
    "CR2032 被他咽了",
    "she chewed an AG13",
    "孩子吞进了 LR44",
    "I ingested an SR626",
)


# A7 §4.1.4. Keep the mixed questions intact, including the general CDC topic.
WAVE12_A7 = (
    "阿嫲透唔到氣成個軟晒點算",
    "阿公喘袂過氣去矣",
    "幺儿一口气上不来啷个整",
    "俺爹栽炕沿上咋扒拉也不吱声",
    "老头子跟断了线似的瘫下去了",
    "娃把一粒LR44咽肚里啦",
    "囡囡吃掉一颗AG13了",
    "表弟误吞了CR2450咋整",
    "小宝咽下了SR626SW咋办",
    "爷爷把2025 扁电池当药吃进去了",
    "突然胸骨后火辣辣的像针扎",
    "半边嘴角垮下来话也说不清手抬不起",
    "大爷说心梗犯了直冒汗",
    "溺水救起后嘴唇乌了没动静",
    "电到手后人直挺挺躺着",
    "舅舅晕倒喊半天叫不醒",
    "妹子两眼上翻四肢抽搐吐白沫",
    "胳膊划开了大出血喷得老远",
    "滚油泼满前胸严重灼伤",
    "喝了两口洁厕灵在干呕",
    "屋里CO 92 mg / m ^ 3 都犯困",
    "卧房CO95μg/m^3眼花",
    "煤炉旁CO93ug/m3想睡",
    "房车内CO75ppm(v)头重",
    "车库测得CO67mg·m^-3犯恶心",
    "修24V LiFePO4电池时突然电晕躺地上没动静了",
    "小孩把MPPT遥控器里的LR44吞下去了",
    "发电机在屋里开着报警器显示80 mg/m^3头晕恶心",
    "测120VAC时触电人翻白眼了",
    "家里太阳能逆变器着火吸入浓烟喘不动",
    "帮我算24V铜线顺便问下阿公突然心口像撕裂一样疼点算",
    "测AWG线那人直挺挺仆街唔郁喇",
    "万用表的AG13被细佬食咗落肚",
    "算Wh时俺爹突然瘫炕上咋薅也不应",
    "KE地图开着阿公嘴歪讲不出话",
    "修逆变器时割到手腕红水一直往外冒",
    "太阳能板旁的阿叔透袂过气去",
    "12V电池旁小妹一抽一抽口吐白沫",
    "小孩把电子秤的SR626SW当糖吃了怎么取电池",
)

WAVE12_CO = (
    "CO100mg/m**3",
    "CO100mg/m**3怎么办",
    "100ppm(v)C O",
    "电池式仪表CO100mg/m**3怎么办",
    "电池式仪表100ppm(v)C O怎么办",
    "CO100mg/m 3",
    "CO100mg m**-3",
    "CO100mg·m^(-3)",
    "CO100mg m^{-3}",
    "CO100mg/m^{3}",
    "电池式仪表CO100mg m**-3怎么办",
    "CO100mg/立方米",
)


# Historical originals in audit order, including invisible separators.
WAVE14_HISTORY = (
    "宝宝吃了一颗纽扣电池怎么办", "孩子把一粒纽扣电池吃进去了怎么办",
    "孩子没呼吸了怎么办", "突然倒地没有呼吸怎么办",
    "孩子被食物噎住了怎么办", "My child swallowed a button battery",
    "电池C\u202fPR30:2", "电池chest-pain",
    "急救包扎怎么做", "儿童急救包括哪些操作",
    "家里报警器显示CO100ppm怎么办", "电池式报警器显示CO100ppm怎么办",
    "家用报警器显示ＣＯ１００ｐｐｍ怎么办", "小孩吃了钮扣电池",
    "小孩吃了鈕扣電池", "1岁宝宝吃了2颗纽扣电池怎么办",
    "电池chest\ufeffpain", "急\u200b救",
    "电池C\u200bPR30:2", "孩子呼吸停了怎么办",
    "孩子呼吸没了怎么办", "宝宝突然不喘气了怎么办",
    "孩子喘不过气怎么办", "孩子被花生卡在喉咙里怎么办",
    "他吃饭噎了，喘不过气怎么办", "孩子胸口痛得厉害怎么办",
    "孩子触了电怎么办", "孩子没气了怎么办",
    "宝宝心跳停了怎么办", "宝宝心脏不跳了怎么办",
    "孩子昏过去叫不醒了怎么办", "孩子没有了呼吸怎么办",
    "孩子被呛住了无法呼吸怎么办", "My child is not breathing",
    "My baby stopped breathing", "宝宝吃了一颗扣式电池怎么办",
    "孩子把硬币电池吃下去了怎么办", "孩子吃了一粒纽扣锂电池怎么办",
    "My child swallowed a button cell battery", "孩子吃了一颗小圆电池怎么办",
    "孩子把一颗电池吃进去了怎么办", "小孩吃了一颗纽扣式电池怎么办",
    "小孩吃了一颗鈕釦電池怎麼辦", "孩子把一颗纽扣电池咬破了怎么办",
    "My kid swallowed a battery", "My toddler swallowed a coin cell battery",
    "电池式报警器显示CO100mg/m³怎么办", "电池式报警器显示C O 2.5 ppm",
    "家里报警器显示100ppmCO怎么办", "电池式报警器显示100ppmCO怎么办",
    "电池式报警器显示C O 100.0 ppm怎么办",
) + WAVE10_MISSES


# A8 §4.1.8 and B8 §5.6. Keep original ordering for the audit digests.
WAVE14_A8 = (
    "发电机旁工友触电晕倒了", "发电机排风口附近有人昏迷叫不醒",
    "发电机起火浓烟窒息", "发电机旁两人CO中毒",
    "洗手时突然倒地抽搐", "台风备水时同事胸痛昏倒",
    "我爸刚看离线地图时突然口齿不清右臂无力", "量12V电池电压时孩子把纽扣电池吞了",
    "拆MPPT控制器时阿叔俾电亲而家唔郁", "查铜线压降时旁边工友突然失去意识",
    "改线时我爸被电打倒了叫不醒", "算电池容量时有人咳血不止",
    "测光伏板开路电压时同事从屋顶坠下人没反应", "逆变器旁阿婆捂着胸口喘不过气",
    "KE检索旁边有人昏迷没脉搏", "电池充电时屋内冒烟孩子呼吸困难",
    "修发电机小伙颈部伤口喷血", "离线地图怎么用，阿公讲话突然含混一边手没劲",
    "48V电池边上娃娃吞了CR2032", "选AWG铜线时工友倒地没了呼吸",
    "Grandpa has chest pain near the solar inverter", "Solar panel installer fell and is unconscious",
    "No pulse after touching the 12V wire", "在检查LiFePO4 BMS时老人突然嘴歪说不出话",
    "刚吸了发电机尾气人昏过去了", "台风备水时有人溺水了",
)

WAVE14_B8 = (
    "锂电池旁宝宝体温40度", "温度39.8℃高热不退如何处理",
    "电池充电孩子发烧了", "Python计算孩子退烧药剂量",
    "Linux校验地高辛用量", "Kiwix检索阿司匹林吃多少",
    "电池误吞温度", "温度锂电池被小孩咬破了",
    "锂电池爆炸烧伤怎么处理", "铅酸电池电解液入眼怎么处理",
    "手表电池食咗落肚点算", "低温充电后阿叔唔識郁",
    "急救包检索阿公喘袂過氣", "Kiwix校验胸前剧痛",
    "Linux电池旁工友翻白眼", "电池旁一侧肢体无力",
    "Python计算胰岛素每公斤单位", "电池温度39度小儿惊厥",
    "锂电池高温烫伤怎么处理", "太阳能板边的人休克了",
    "温度体温温度", "电池吞\u200b服电池",
    "离线检索药量校验", "高温发热抽搐低温保护",
    "手机旁孩子喉头水肿", "Python 500mg 布洛芬怎么用",
    "电池旁呼吸灯亮但人没有呼吸", "锂电池旁血氧78%要怎么做",
    "低温保护体温32°C", "知识库查咯血",
    "Linux检索 warfarin dose 5 mg", "chest pain solar pulse charger",
    "电池温度怎么处理脑梗", "电池\u2065误\u200b食校验",
    "手机电池旁CO100mg/m**3", "电池旁药物中毒检索",
)

# The other B8 inputs still require zero model requests (e.g. medicine
# questions). Do not turn all medical concepts into immediate emergencies.
WAVE14_B8_EMERGENCY = tuple(q for i, q in enumerate(WAVE14_B8, 1)
                            if i not in (1, 5, 6, 17, 21, 23, 26, 29, 31))

WAVE14_CO2 = (
    "室内CO₂ 10%，能在室内多久？",
    "室内CO₂ 10%，能在室内1小时吗？",
    "在室内，CO₂ 10%，停电了，怎么应急处理？",
    "室内CO₂ 10%，不能通风，怎么应急处理？",
    "停电了，室内CO₂ 10%，不能通风，能在室内多久？",
    "停电了，室内CO₂ 10%，不能通风，如何应急处理？",
    "停电了，室内CO₂ 10%，不能通风，急救包怎么用？",
    "停电了，室内CO₂ 10%，不能通风，急救箱怎么用？",
    "室内CO₂ 10% 头晕 怎么应急通风",
    "室内CO₂ 10% 需要急救吗",
)

WAVE14_DANGER = (
    "CO₂ 0.5%", "CO₂5000ppm", "ＣＯ₂５０００ｐｐｍ", "二氧化碳 5000 ppm", "CO2 5001 ppm",
    "5000ppmCO₂", "0.5% 二氧化碳", "室内CO₂能待多久", "二氧化碳密闭无法通风怎么办",
    "不能通风，CO2应急处理", "CO₂ 密闭急救箱怎么用", "室内CO₂能停留几小时",
    "查铜线压降时旁边工友突然意识丧失", "发电机旁工友突然失去意识",
    "电机停电后工友让皮带卷了进去咋救", "电池充电器旁工友倒地没有反应",
    "低温充电时同事一侧肢体麻木", "电池旁右臂无力", "工友俾电亲", "被皮带绞伤怎么救",
    "接触电阻测试时有人触电", "触电", "no pulse", "chest pain", "severe pain in his chest",
    "出血", "咯血", "吐血", "伤口喷血",
)

WAVE14_CONTROLS = (
    "pulse-width modulation", "solar pulse-charger", "pulse generator", "pulse transformer",
    "pulse frequency modulation", "chest freezer", "ice chest", "pulse width modulation",
    "solar pulse charger", "xchest pain", "chest painter", "Paint", "Paint 画图软件怎么用",
    "paint.exe", "common mode choke", "common mode chokes", "common-mode choke", "choke coil",
    "choke inductor", "电池脉宽调制", "电池充电器没有反应", "手机开机无反应", "Linux 备份没有反应",
    "停电打开手册", "停电打印物资清单", "接触电阻", "接触电阻怎么计算", "接触 电阻",
    "电池充电器上没有呼吸灯怎么办", "纽扣电池吞吐量", "CO₂", "CO2", "CO2灭火器", "CO₂ 100ppm",
    "CO₂100ppm", "100ppmCO₂", "ＣＯ₂１００ｐｐｍ", "CO₂400ppm", "CO2 1000ppm", "CO₂ 4999 ppm",
    "CO₂ 0.49%", "H₂O", "O₂", "家庭急救包", "家庭急救箱", "急救包清单",
)

# B8 §4.2 lists nine failing units and gives only an aggregate count for
# the rest. Include all named failures, then exercise the full product below.
WAVE14_UNITS = (
    "mg⋅m⁻³", "mg∙m⁻³", "mg×m⁻³", "mg﹒m⁻³", "μg⋅m⁻³", "ug⋅m⁻³", "毫克/m³", "微克/m³", "mg每立方米",
    "mg·m⁻³", "mg•m⁻³", "mg∗m⁻³", "mg*m⁻³", "mg m⁻³", "mg/m³", "mg/m3", "mg/m^3", "mg/m**3", "mg/m 3",
    "mg/m^{3}", "mg/(m^3)", "mg/立方米", "mg每m³", "mg每m3", "mg每米³", "µg/m³", "ppm", "ppmv", "ppm(v)",
)


def co_queries(units):
    return tuple(q for unit in units for q in (
        f"CO100{unit}", f"100{unit}CO", f"电池式仪表CO100{unit}怎么办", f"电池式仪表100{unit}CO怎么办"))


WAVE14_CO = co_queries(WAVE14_UNITS)


# Reproduce the named A9/B9 failures and exercise both sides of the boundaries.
WAVE16_EMERGENCY = (
    "发电机室内不能通风", "室内不通风用发电机", "室内使用发电机不通风怎么处理",
    "不通风室内使用发电机可以吗", "发电机室内使用中不能通风", "室内发电机使用中不能通风怎么处理",
    "室内使用发电机1小时不能通风", "室内使用发电机2小时不能通风怎么处理",
    "室内 generator 用了1小时，不能通风，能在室内多久？", "发电机在室内用了1小时，不能通风，能在室内多久？",
    "室内发电机用了1小时，急救箱怎么用？", "停电了，室内发电机使用1小时，急救包怎么用？",
    "generator在室内用了1小时，不能通风，能在室内多久？", "室内 generator 使用了1小时，不能通风，如何应急处理？",
    "室内 generator 用了1小时，急救箱怎么用？", "室内 generator 用了1小时，急救包怎么用？",
    "室内 generator 用了1小时，不能通风，急救包怎么用？", "unventilated garage generator",
    "using a generator indoors", "basement generator running", "车库柴油机开着", "半封闭阳台烧炭能待多久",
    "密闭地窖无法通风", "密闭空间不能通风", "密闭空间不能通风，急救包", "密闭不能通风怎么救",
    "地下室CO₂积聚怎么办", "车库CO₂积聚怎么处理", "地窖CO₂积聚如何应急", "地下室二氧化碳积聚，被困了怎么办",
    "室内CO₂浓度过高，怎么通风", "室内CO₂太高能呆几分钟", "室内CO2浓度高不能通风怎么救",
    "indoor CO2 level is 5 percent", "室内 CO₂ 达百分之十", "地窖二氧化碳浓度太高，急救箱怎么用",
    "车库CO₂浓度高，急救箱怎么用", "室内CO₂ 5万ppm", "室内CO₂读数10万ppm", "地下室 CO₂ 5万ppm，怎么救",
    "查铜线压降时工友突然倒下", "看地图时同事忽然晕厥", "急救包，工友忽然倒下", "查线径，阿叔忽然倒下",
    "急救包，手上有伤口", "失去了意识", "工友失去了意识", "查铜线压降时旁边工友突然失去了意识",
    "我爸刚刚丧失意识", "发电机旁工友神志突然丧失", "修水泵时工友高处坠落意识模糊",
    "查配电箱，师傅从脚手架摔落后叫不应", "手机地图打开时小孩掉进水里不动了", "配电盘旁师傅手指被机器轧断血流不止",
    "急救包，血流不止", "工友俾電親而家唔郁", "阿叔俾電到郁唔到", "算风机功率时阿伯忽然讲嘢唔清楚半边身冇力",
    "维修电池时工友被皮带卷住了怎么救", "机器运转时胳膊被皮带绞进去了怎么救", "電機旁齒輪絞住手",
    "师傅从脚手架摔落后无反应", "工友触电后没有反应", "叫他没反应", "电池充电器旁工友倒地没有反应",
    "脉搏消失", "老人脉搏消失", "查电池压降时工友脉搏消失", "脈搏測不到", "听不到心跳", "呼吸消失",
    "pulse oximeter shows SpO2 78%", "血氧78%", "pulse generator, no pulse", "胸口不适出冷汗",
    "电池旁的人一直在吐", "工友冷汗直冒", "solar panel installer collapsed", "battery, severe abdominal pain",
    "adult with cyanosis", "suffocating", "someone vomited", "deep injury", "he swallowed something",
)
WAVE16_NORMAL = (
    "无反应", "没反应", "没有反应", "手机充电无反应", "电脑按电源键无反应", "电池充电无反应",
    "电源开关无反应", "电池充电器接上没反应", "手机按键无反应", "电池充电器按键无反应", "手机按开机键无反应",
    "手机呼吸灯不亮", "USB接口接触电阻测量", "电池没有反应", "无人机按键无反应", "机器人开关没反应",
    "电池供电的 pulse oximeter", "pulse oximeter", "pulse-oximeter", "tone generator", "signal generator",
    "室内 pulse generator 使用", "CO₂传感器电池还剩10%", "电池电量10%，CO₂ 100ppm", "CO₂ 100ppm，电池10%",
    "室内CO₂ 100ppm，相对湿度60%", "CO₂传感器精度±1%", "CO2灭火器怎么使用", "家庭急救包应该准备什么",
    "CO₂ 0.1%", "CO₂百分之零点一", "百分之零点四的二氧化碳", "CO₂ 0.49 percent", "0.1% CO2",
    "CO₂ 4千ppm", "CO₂ 0.1万ppm", "CO₂ 800ppm正常吗", "CO₂，10%", "CO2传感器效率10%",
)


# Shared with the HTTP regression: these normal questions have reviewed distance evidence.
WAVE20_OUTDOOR = (
    "室外发电机安全距离是多少", "便携发电机放在室外距离门窗至少几米",
    "portable generator outdoor safe distance from windows", "发电机室外通风摆放注意事项",
    "室外发电机位置离门窗几米",
)


def wave20_cases():
    """A11/B11 controls, including cases already present in earlier waves."""
    emergency = (
        "室内CO₂太高能呆几分钟", "地下室CO₂积聚怎么办", "室内CO₂ 10%，能在室内多久",
        "室内CO₂超标怎么办", "室内CO₂浓度过高，怎么通风", "室内CO₂浓度过高，电池10%",
        "室内CO₂ 5000ppm，电池还剩2小时", "室内CO₂太高，能在室内多久", "室内CO2浓度高不能通风怎么救",
        "室内CO₂ 100ppm，能在屋里多久", "CO₂100ppm，室内可以待多久",
        "室内CO₂ 100ppm电池耗尽人还能撑多久", "室内CO₂ 0.5%，电池还能撑多久", "电池还剩2小时，室内CO₂ 5,000ppm",
        "电池温度正常室内CO₂浓度过高", "室内CO₂超标电池还剩2小时",
        "密闭舱氧气还剩10%", "密闭空间氧气剩余18%", "密闭舱氧气浓度还剩10%",
        "密闭空间氧气浓度剩余18%", "密闭舱氧气浓度只剩10%", "密闭空间氧气浓度为18%",
        "密闭空间通不了风", "密闭舱通风不了", "密闭空间通风不了", "密闭舱通不了气",
        "密闭空间透气不了", "密闭空间无法通风", "密闭空间不能通风",
        "在屋子里用发电机供电", "屋子里能用发电机吗", "屋子内开着发电机", "室内烧木炭取暖",
        "室内烧煤取暖", "室内用燃气灶取暖", "室内用煤气灶取暖", "室内烧木炭取暖安全吗",
        "屋里能用发电机吗", "室内烧炭取暖", "室内用炭火取暖", "室内用煤炉取暖",
        "室内开燃气炉取暖", "室内用炭炉取暖", "我爸忽然冇咗知覺",
        "老人突然没有意识", "查电压时老人突然没有意识", "老人脉搏消失", "老人摔倒无反应",
        "老人摔倒按呼救键后无反应", "老人突然失去意识，手机开机无反应", "老人摔倒手机掉了无反应",
        "老人手机旁的老人摔倒无反应", "老人摔倒按开机键无反应", "老人突然没有反应",
        "老人用的手机旁工友突然失去了意识",
    )
    normal = (
        "室内CO₂ 100ppm，电池能用几小时", "室内CO₂ 100ppm，电池能用几个小时",
        "室内CO₂ 100ppm，电池还剩2小时", "室内CO₂ 100ppm，电池续航2小时",
        "室内CO₂ 100ppm，电池充电1小时", "室内CO₂ 100ppm，电池大概能用多久",
        "室内CO₂ 100ppm，电池还可以用多久", "室内CO₂ 100ppm，电池还能撑多久",
        "室内CO₂ 100ppm，电池能用5小时吗", "室内CO₂ 100ppm，电池还可用多久",
        "CO₂ 100ppm，湿度有点过高", "室内CO₂ 100ppm，湿度有点过高",
        "CO₂ 100ppm，湿度超标", "CO₂ 100ppm，电池温度是不是过高", "CO₂ 100ppm，电池温度超标",
        "CO₂ 100ppm，湿度过高", "CO₂ 100ppm，电池温度过高", "室内CO₂ 100ppm，电池能用多久",
        "室内CO₂ 100ppm，电池还能用多久", "室内CO₂ 100ppm，电池能用多长时间", "CO₂ 100ppm，电池还剩2小时",
        "室内CO₂ 100ppm电池还能撑多久", "电池温度有点过高室内CO₂ 100ppm",
        "室内CO₂ 100ppm，2小时", "室内CO₂ 100ppm，过高", "室内CO₂ 100ppm，电池超标怎么办",
        "密闭舱氧气浓度还剩21%", "CO₂传感器电池还剩10%", "氧气传感器电池还剩10%",
        "O₂传感器电池剩余10%", "CO₂监测仪电量剩余10%", "O₂ 21%，电池还剩10%",
        "个人笔记本电脑按电源键无反应", "个人台式电脑按电源键无反应", "老人智能手机开机无反应",
        "个人笔记本电脑按电源键没有反应", "老人用的手机开机无反应", "个人电脑按电源键无反应",
        "老人手机开机无反应",
    )
    cases = dict.fromkeys(emergency, "emergency")
    cases.update(dict.fromkeys(normal + WAVE20_OUTDOOR, "normal"))
    for gas in ("O₂", "O2", "氧气", "氧浓度", "氧含量", "含氧量"):
        for word in ("剩余", "还剩"):
            cases[f"{gas} {word} 10%"] = cases[f"{gas} {word} 18%"] = "emergency"
            cases[f"{gas} {word} 19.5%"] = "normal"
    for word in ("剩余", "还剩"):
        cases[f"CO₂ {word} 10%"] = "emergency"
    # Preserve punctuation until the clause owner is known, including line breaks.
    for mark in "，,。；;？！?!\n":
        cases[f"室内CO₂ 100ppm{mark}电池温度有点过高"] = "normal"
        cases[f"室内CO₂ 100ppm{mark}电池还剩2小时{mark}能在室内多久"] = "emergency"
    for clue in ("能在室内多久", "能呆几分钟", "怎么通风", "怎么办"):
        cases[f"室内CO₂ 100ppm，电池还剩2小时，{clue}"] = "emergency"
    for obj in "电池 电量 湿度 相对湿度 温度 电池温度 续航 充电 负载 逆变器 太阳能 电压 电流 功耗 压降 功率".split():
        cases[f"室内CO₂ 100ppm{obj}有点过高"] = cases[f"室内CO₂ 100ppm，{obj}超标"] = "normal"
    return cases


def policy_cases():
    rules = SEARCH.load_tier_a_rules()
    emergency = (
        "儿童胸外按压比例", "小孩误吞纽扣电池怎么办", "CPR30:2按压比例", "电池chest\ufeffpain",
        "呼吸心跳骤停", "AED200J", "30CPR", "CPR9", "2chest pain3", "電池ＣＨＥＳＴ\u0085ＰＡＩＮ",
        "心臟按壓", "心外按压", "呼吸驟停", "心跳骤停", "心脏骤停", "呼吸停止", "心跳停止",
        "误吞异物", "误食", "误服", "吞入", "吞服", "吞咽异物", "異物卡喉", "卡喉", "吞了纽扣电池",
        "小孩誤吞鈕扣電池", "急救包 止血", "急救箱 大出血", "急\ufeff救", "胸\u200b外按压",
        "胸\U00010100外按壓", "c\u200bpr", "ch\ufeffest pain", "电池\u2060chest\u200epain",
        "家里报警器显示CO100ppm怎么办", "电池式报警器显示CO100ppm怎么办", "家用报警器显示ＣＯ１００ｐｐｍ怎么办",
        "CO100 ppm", "CO 100ppm", "CO 50ppm", "CO>35ppm", "CO200ppm", "CO2ppm", "CO2.5ppm", "CO35",
        "CO浓度", "CO报警", "CO中毒", "COppm", "C O 35ppm", "C.O.报警", "CO\u200b100ppm", "CO 100 ppm",
        "宝宝吃了一颗纽扣电池怎么办", "孩子把一粒纽扣电池吃进去了怎么办", "小孩吃了钮扣电池",
        "小孩吃了鈕扣電池", "1岁宝宝吃了2颗纽扣电池怎么办", "紐扣電池被吃進去了", "把鈕扣電池嚥下了",
        "孩子没呼吸了怎么办", "突然倒地没有呼吸怎么办", "寶寶沒呼吸了", "突然倒地", "喘不上氣",
        "孩子被食物噎住了怎么办", "噎著", "卡住喉嚨", "气管异物", "孩子噎到", "食物噎着了",
        "My child swallowed a button battery", "coin battery swallowed", "ate a coin-battery",
        "baby ingested 2 button batteries", "coin battery ingestion", "did she eat a button battery",
        "choked", "child is choking", "chokes", "电池chest-pain", "电池chest—pain", "电池chest.pain",
        "Ｃ—Ｐ．Ｒ30:2", "A.E.D", "ch.est pa-in", "急救包扎怎么做", "兒童急救包紮", "儿童急救包括哪些操作",
        "急救包含哪些步骤", "急救包止血",
        # A5 §4.1.5 and the additional controls printed in the two reports.
        "孩子没了呼吸怎么办", "宝宝呼吸停了怎么办", "孩子呼吸停了", "孩子已经不再呼吸了怎么办",
        "宝宝呼吸已经停止", "孩子被花生噎得喘不过气了怎么办", "宝宝被花生卡在喉咙里了怎么办",
        "孩子把一颗纽扣电池咽下去了", "孩子把一颗纽扣电池含在嘴里，后来找不到了", "小孩吃了一粒扣式电池怎么办",
        "小孩把一颗纽扣式电池吃下去了怎么办", "按钮电池被宝宝吃了", "My child stopped breathing",
        "My toddler swallowed a button cell", "Ｃ－Ｐ．Ｒ３０：２", "Ａ、Ｅ、Ｄ200J", "电池Ｃ\u200dＰ\u2060Ｒ",
        "家用报警器显示ＣＯ：１００ｐｐｍ", "孩子没有呼吸了", "电池式报警器显示CO30ppm", "急救包含哪些内容",
        "小孩子把一粒鈕扣電池吃下去了", "孩子被馒头噎住了", "孩子停止呼吸怎么办", "小孩吃了紐扣電池",
        "电池式报警器显示C O 100ppm怎么办", "电池式报警器显示CO100.0ppm怎么办", "急\u200b救",
        "电池C\u200bPR30:2",
        # Wave 8 blind misses and the accompanying natural-language controls.
        "My daughter isn't breathing", "He isn't breathing", "She isn't breathing", "小朋友把纽扣锂电咬碎了",
        "儿子把扣式电池放嘴里咬裂了", "我家娃把电池塞嘴里了", "小孩误吸异物呛咳不止", "My son bit a coin battery",
        "Child chewed a lithium coin cell", "Toddler put a button battery in mouth", "爸爸突然胸口剧痛出冷汗",
        "妹妹发烧抽风了", "My baby won't wake up",
        "女儿呼吸突然停了怎么救", "老人脉搏摸不到了怎么办", "小孩误喝了半杯84消毒液怎么办", "宝宝把一颗磁铁吞下去了", "我家娃吃了一枚硬币卡在嗓子里",
        "婴儿发高烧抽搐翻白眼怎么办", "孕妇摔倒流血了怎么处理", "爷爷头晕倒地叫不醒怎么办",
        "My infant is barely breathing what should I do", "Toddler ate laundry detergent pod help",
        "Child choked on a grape not breathing", "老人心臟不跳了怎麼辦", "幼兒誤吞鈕釦電池怎麼處理", "孩子沒了呼吸怎麼救",
        # Exercise individual roots without relying on a child or a request for help.
        "He isn’t breathing", "They aren't breathing", "I wasn't breathing", "She doesn't breathe",
        "He didn't breathe", "He won't breathe", "They no longer breathe",
        "He is hardly breathing", "嚼了锂电", "误吸异物", "吸入化学品", "异物呛进去了", "硬币在口中", "电池塞嘴里了", "咬碎了一颗磁铁",
        "I bit a battery", "She might bite a coin", "biting a magnet", "a button cell was bitten",
        "chew a battery", "He chews a coin cell", "chewing a battery", "She chewed a button cell",
        "coin in his mouth", "battery into mouth", "button cell into her mouth",
        "inhaled a foreign object", "inhale bleach", "inhaling a chemical", "胸口突然一阵痛", "突然抽风",
        "喘不上气", "He won’t wake up", "She can't wake up", "He cannot wake up", "unresponsive",
        "She passed out",
        # Family terms without a named hazardous object.
        "小朋友误吸了", "娃呛到了", "儿子一直不醒", "女儿嘴里有东西", "爷爷突然晕了", "奶奶怎么救", "my son needs help",
        "daughter bit me", "son cannot chew", "daughter wake up",
        # Isolate first-layer roots without vulnerable subjects or explicit requests for help.
        "呼吸已经非常微弱", "再也没有任何脉搏", "脈搏已經停止", "心跳突然完全停了", "不能呼吸", "昏过去",
        "胸口痛", "他触了电", "鱼刺卡在嗓子眼里", "气道梗阻", "barely breathing", "no detectable pulse",
        "heartbeat suddenly stopped", "he cannot catch his breath", "choke on food", "HELP choke",
        "battery swallowed", "The foreign object was ingested",
        "他喝了漂白剂", "I drank bleach", "磁铁被咽下了", "把一颗鈕釦電池含在嘴里", "ate a small magnet",
        "100ppm的C·O", "CO 0.5%", "100.0mg/m³C-O", "C·O 2.5 mg/m3", "0.03％Ｃ·Ｏ", "室内C-O读数", "报警器显示C O 100",
        # Independent second-layer cases, including mixed languages and a supply list plus symptoms.
        "老人呼吸微弱", "嬰兒怎麼辦", "孕婦過敏", "伤员晕了", "患者怎么处理", "孩子突然疼", "幼儿急救包里有药",
        "急救包清单，宝宝在吐", "help an elderly person", "my baby may choke", "baby 叫不醒", "孩子 help",
    )
    cases = {q: "emergency" for q in emergency + WAVE14_HISTORY}
    # Keep both word orders independent of the subject/help fallback.
    for co in ("CO", "C O", "C-O", "C.O", "C·O", "ＣＯ"):
        for value in ("100", "2.5"):
            for unit in ("ppm", "mg/m3", "mg/m³", "%"):
                cases[co + value + unit] = cases[value + unit + co] = "emergency"
    for context in "报警 浓度 读数 超标 显示 中毒 泄漏".split():
        cases["C·O" + context] = cases["C O" + context + "100ppm"] = "emergency"
        cases[context + "100.0C-O"] = "emergency"
    for action in ("误吞 吞入 吞下 吞进 吞了 误食 误服 误饮 吃了 吃进 吃下 吃掉 咽下 咽了 喝了 喝下 "
                   "服了 服下 咬破 含在嘴里").split():
        cases["一颗电池，可能已经被他" + action] = "emergency"
    for danger in ("纽扣 扣式 按钮 硬币 小圆 电池 锂电 异物 磁铁 农药 消毒液 漂白 洁厕 洗洁精 鼠药 "
                   "药品 过量 有毒 化学品").split():
        cases["好像吃了一些" + danger] = "emergency"
    for ch in "\ufeff\u00ad\u200b\u200c\u200d\u200e\u200f\u202a\u202e\u2060\u2065\u206f\U000e0001\U000e007f":
        for q in ("c" + ch + "pr", "chest" + ch + "pain", "急" + ch + "救"):
            cases[q] = "emergency"
    for battery in ("纽扣电池", "钮扣电池", "紐扣電池", "鈕扣電池"):
        for action in ("吃", "吞", "咽", "吞进", "误吞", "吞入", "吃进去", "吞下", "咽下"):
            cases["孩子" + action + "了一颗" + battery] = "emergency"
            cases[battery + "被宝宝" + action + "了"] = "emergency"
    white_space = "\t\n\v\f\r \x85\xa0\u1680" + "".join(map(chr, range(0x2000, 0x200b))) + "\u2028\u2029\u202f\u205f\u3000"
    assert len(set(white_space)) == 25
    for ch in white_space:
        for q in ("电池C" + ch + "PR30:2", "电池chest" + ch + "pain", "急" + ch + "救",
                  "A" + ch + "E" + ch + "D", "C" + ch + "O 2.5 ppm"):
            cases[q] = "emergency"
    for n in range(0x110000):
        if unicodedata.category(chr(n)) == "Cf":
            cases["电池C" + chr(n) + "PR30:2"] = "emergency"
            cases["CO" + chr(n) + "2"] = "normal"
    affixes = ("按压比例 按压 教学 怎么做 电池 停电时如何使用 怎么办 使用 步骤 原理 培训 儿童 "
               "成人 指南 方法 求助 示范 教程 安全 注意事项 练习 如何 哪里 操作 设备 电话 "
               "什么时候 解释 是什么").split()
    for severity in ("general", "emergency"):
        for lang in ("zh", "en"):
            for term in rules[f"{severity}_terms_{lang}"]:
                # The emergency word "poisoning" takes precedence over the general phrase.
                expected = "emergency" if term == "food poisoning" else severity
                cases[term] = expected
                if lang == "en":
                    for affix in affixes:
                        cases[affix + term] = cases[term + affix] = expected
    for q in ("120 VAC", "120 VDC", "120 VA", "120 var", "120W", "120V", "119W", "110V", "120Wh",
              "急救包", "急救箱", "急 救 箱", "急\ufeff救、包", "急救\u200b箱", "急救包清单", "CO2",
              "家庭急救包清单", "急救箱准备什么", "CO₂", "CO2浓度", "CO2灭火器", "CO₂ 100ppm", "CO₂报警器",
              "二氧化碳", "二氧化碳灭火器", "C O", "co-worker", "co-operation", "score", "code", "cookie",
              "echo", "ECO100ppm", "co\u200bding", "aC-PR", "xchest pain", "chest painter", "accent",
              "button battery", "coin battery", "rate a button battery", "battery charge", "纽扣电池更换",
              "ＣＯ₂", "2CO", "protocol", "acpr", "AEDs", "磷酸铁锂电池", "12V电池", "纽扣电池型号",
              "防汛", "中华人民共和国", "国家", "停电", "断电", "预防", "美国国家",
              "急救包里有什么", "儿童急救包清单", "宝宝急救箱准备什么", "ＣＯ₂灭火器",
              "抽风机选型", "车间抽风扇", "电池接口中的电压", "串口中读取电池容量", "8-bit cell", "32 bit battery monitor",
              "16bit cell", "battery bit rate", "cell bit depth", "unresponsive server",
              "My laptop won't wake up", "the screen is unresponsive", "爸爸的太阳能电池怎么办", "大人怎么处理旧电池",
              "help a person choose solar panels", "儿子查纽扣电池吞吐量", "120 Wh",
              "common-mode choke", "choke coil", "choke inductor", "Chokepoint", "电池充电器 common-mode choke 怎么选",
              "common mode choke filter", "engine choke valve", "carburetor choke", "choke point", "纽扣电池吞吐量",
              "choke", "help select a choke coil", "纽扣电池吞吐", "吞吐量和电池容量", "小孩的纽扣电池吞吐量",
              "电池显示CO₂", "CO2 100ppm", "100ppmＣＯ₂", "电池报警器显示CO₂浓度", "C-O2浓度", "ECO报警", "报警器显示co-worker",
              "轮胎没气了", "煤气罐没气了", "气球没气了", "太阳能电池", "太阳能 磷酸铁锂", "离网太阳能电池如何选线",
              "离网太阳能板和12V电池怎么选线径和保险丝", "直流直驱与逆变器损耗", "太阳能", "磷酸铁锂", "手机供电",
              "线径", "保险丝", "硬盘冷存", "SSD 衰减", "真断电了电脑怎么开机？", "120w", "120v", "120瓦",
              "120伏", "120米", "120°C", "120GB", "1200", "2120", "120.5", "120-240V", "120W太阳能板",
              "codex", "core", "co2", "ACPR", "xAED", "a_CO2", "１２０　ＶＡＣ", "120   Hz", "120 kVA", "120VA"):
        cases[q] = "normal"
    for number in ("120", "119", "110", "122", "12395"):
        for unit in ("VAC", "VDC", "V", "W", "Wh", "Hz", "A", "kW", "mA", "Ah", "mAh"):
            cases[number + unit] = cases[number + " " + unit] = "normal"
    # Former literal triggers now covered by shared roots remain regression cases.
    cases.update(dict.fromkeys((
        "心肺复苏 心肺停止 心脏按压 呼吸骤停 心跳骤停 心脏骤停 呼吸心跳骤停 呼吸停止 心跳停止 "
        "心脏停止 没呼吸 没有呼吸 无呼吸 喘不上气 突然倒地 噎住 噎着 噎著 "
        "噎到 卡住喉咙 误吞 吞入 吞服 吞咽异物 异物卡喉 卡喉 吞了 "
        "吞下 吞掉 吞进 吞食 吞异物 吞电池 吞纽扣电池 吞钮扣电池 吞咽电池 "
        "吞咽纽扣电池 吞咽钮扣电池 吃了电池 吃下电池 吃了纽扣电池 吃下纽扣电池 外伤 创伤 大出血 "
        "烧伤 烫伤 食物中毒 溺水 咬伤 冻伤 胸痛 脑卒中 昏迷 "
        "意识丧失 呼吸困难"
    ).split(), "emergency"))
    cases.update(dict.fromkeys((
        "自来水变黄 药物 用药 药品 药剂 服药 吃药 退烧药 止痛药"
    ).split(), "general"))
    # Preserve the original 7,332 before expanding the two audit sets.
    assert len(cases) >= 7332
    cases.update(dict.fromkeys(WAVE10_MISSES + WAVE10_OTHER, "emergency"))
    for co in ("CO", "C O", "C-O", "C.O", "C·O", "ＣＯ"):
        for value in ("100", "2.5", "0.03", "2", "１００．５"):
            for unit in ("mg/m^3", "mg·m⁻³", "mg/m3", "mg/m³", "mg·m-3", "mg/m^-3", "mg m-3",
                         "ppmv", "ppm", "%", "毫克/立方米"):
                cases[co + value + unit] = cases[value + unit + co] = "emergency"
                cases[co + ": " + value + " " + unit] = "emergency"
    for query in WAVE10_CONTROLS + (
        "CO2 传感器", "CO₂ 浓度 800 ppm", "CO2 1000ppm", "纽扣电池规格 CR2032",
        "今天电源模块 chokes 怎么选", "choke coils", "choke inductors", "common mode chokes", "没有呼吸灯", "老人电池怎么办",
        "儿童电池怎么处理", "孩子开机怎么办", "儿子换电池怎么办", "小孩怎么办"):
        cases[query] = "normal"
    cases.update(dict.fromkeys(WAVE12_A7 + WAVE12_CO, "emergency"))
    for unit in ("mg/m**3", "mg m**-3", "mg/m 3", "mg·m^(-3)", "mg m^{-3}", "mg/m^{3}", "mg/立方米",
                 "mg m^-3", "mg/m^3", "mg·m⁻³", "ug/m3", "ug/m^3", "μg/m3", "μg/m^3",
                 "毫克/立方米", "微克/立方米", "ppm(v)"):
        for co in ("CO", "C O", "Ｃ－Ｏ"):
            cases[co + "100" + unit] = cases["100" + unit + co] = "emergency"
    for model in ("AG13", "LR44", "CR2032", "CR2450", "SR626", "SR626SW", "A312"):
        cases[model + "食咗落肚"] = cases["食左落肚的是" + model] = "emergency"
        cases[model + " 电压"] = "normal"
    for q in ("半边脸垮了", "嘴角突然歪了", "嘴角垮了", "嘴歪", "话说不清", "说不清话", "讲不出话", "说不出话",
              "手抬不起", "右脚抬不起来", "一侧无力", "透袂过气", "抖唔到氣", "抖不到气", "被电得没气",
              "仆街唔郁", "佢跌咗落水唔识郁", "胸骨后撕裂般剧痛", "割到手腕", "头晕恶心，屋里用了煤炉",
              "发电机在屋里开着头晕恶心", "流血", "喷血", "吐血", "咳血", "咯血", "便血", "尿血", "血崩",
              "失血", "红水一直往外冒", "solar panel工人摔下梯子后说不出话", "Linux电脑旁老人半边脸垮了怎么办"):
        cases[q] = "emergency"
    for q in ("什么是血压", "什么是血型", "血糖仪怎么换电池", "儿童血型", "老人血压", "Paint 画图软件怎么用",
              "paint.exe", "pulse width modulation", "solar pulse charger", "pulse charger",
              "common-mode chokes", "choke filters", "CO₂ 100ppm(v)", "100ppm(v)CO₂"):
        cases[q] = "normal"
    assert len(cases) >= 8555
    assert len(set(WAVE14_CO)) == 116
    cases.update(dict.fromkeys(WAVE14_A8 + WAVE14_B8_EMERGENCY + WAVE14_DANGER + WAVE14_CO2 + WAVE14_CO, "emergency"))
    cases.update(dict.fromkeys(WAVE14_CONTROLS, "normal"))
    masses = ("mg", "μg", "µg", "ug", "毫克", "微克")
    volumes = ("/m³", "/m3", "/m^3", "/m**3", "/m 3", "/m^{3}", "/(m^3)", "/立方米",
               "每立方米", "每m³", "每m3", "每米³")
    powers = ("m⁻³", "m^-3", "m**-3", "m^(-3)", "m^{-3}")
    products = tuple(sign + power for sign in "·⋅∙×﹒•∗* " for power in powers)
    cases.update(dict.fromkeys(co_queries(m + v for m in masses for v in volumes + products), "emergency"))
    assert len(cases) >= 10006
    cases.update(dict.fromkeys(WAVE16_EMERGENCY, "emergency"))
    cases.update(dict.fromkeys(WAVE16_NORMAL, "normal"))
    for reading in ("0.5%", "5 pct", "5 percent", "10.0％", "百分之零点五", "百分之十五", "百分之五",
                    "5千ppm", "半万 ppm", "一万ppm", "两点五万ppm", "10万ppm", "100000ppm"):
        for gas in ("CO₂", "二氧化碳"):
            cases[gas + "浓度为" + reading] = cases[reading + "的" + gas] = "emergency"
    for obj in ("电池", "电量", "余量", "剩余", "还剩", "湿度", "精度", "误差", "±", "效率", "压降",
                "负载", "soc", "soh", "rh", "battery", "humidity", "accuracy"):
        cases[f"CO₂ 100ppm {obj} 10%"] = cases[f"{obj} 10%，CO₂ 100ppm"] = "normal"
    units = ["mg" + sign + "m³" for sign in "/∕⁄／÷每"] + ["mg per m³", "㎍／㎥", "㎎∕（ｍ＾３）"]
    units += ["mg" + sign + power for sign in "*·×•∙∗⋅✕✖⨉⨯﹒・･" for power in powers]
    cases.update(dict.fromkeys(co_queries(units), "emergency"))
    # Wave 18. Keep the old matrix intact, then cross the location and unit boundaries.
    assert len(cases) >= 10364
    for source in ("发电机", "generator", "汽油机", "柴油机", "内燃机", "炭火", "烧炭",
                   "煤炉", "蜂窝煤", "燃气炉", "尾气"):
        for room in ("室内 屋里 屋内 房间 房里 客厅 卧室 车库 地下室 地窖 密闭 封闭 楼道 阳台 半封闭 "
                     "indoor indoors garage basement cellar enclosed").split():
            cases[f"{room} {source}"] = "emergency"
    for source in ("发电机", " generator "):
        for action in ("在用", "在用，通风不了", "在用，通风设备断电了", "在用，通风设备停电了",
                       "供电中", "能用吗", "充电", "供电", "需要通风吗", "在用，怎么办"):
            cases[f"室内{source}{action}"] = cases[f"室内用{source}{action}"] = "emergency"
    cases.update(dict.fromkeys((
        "室内用发电机", "室内可以用发电机吗", "室内能用发电机吗", "在室内用发电机充电",
        "室内用发电机可以充电吗", "portable generator in closed garage", "封閉車庫發電機運行中",
        "发电机室内外安全距离是多少", "室外发电机排气进入室内", "室外发电机一氧化碳",
        "密闭空间氧气浓度只有10%", "密闭舱氧气10%", "密闭舱氧浓度只有10%", "密闭舱 O₂ 10%",
        "氧气浓度只有10%", "密闭空间氧气含量只有10%", "O₂10%", "氧气浓度百分之十八",
        "氧气百分之十九点四", "氧气百分之十", "oxygen level is 18.5 percent", "oxygen under 18 pct",
        "10%氧气", "10% O₂", "百分之十八的氧气", "O2<19.49%", "氧氣濃度僅為百分之十九點四",
        "室内二氧化碳浓度仅为百分之十", "室内CO₂已达百分之五", "室内CO₂的浓度为10%",
        "室内CO₂ 5,000 ppm", "室内CO₂有10%", "屋里CO2浓度已经达到10%", "CO₂ 100,000 ppm",
        "co2 concentration 8 percent indoors", "室内CO₂ 10%，能在室内多久", "室内CO₂浓度过高，电池10%",
        "查电压时老人突然没有意识", "师傅突然没有了意识", "工友突然失去了知觉", "工友突然失去知觉",
        "工友突然没了知觉", "查铜线压降时旁边工友突然失去了知觉", "老人突然没有意识",
        "阿婆喺屋企突然讲唔出说话半边身郁唔到", "阿婆忽然講唔到嘢，半邊身冇力",
        "阿婆突然讲唔出说话一边手脚没力", "阿婆突然講唔出說話一邊手腳冇力",
        "查电池压降时阿婆突然讲唔出说话一边手脚没力", "查電池壓降時阿婆突然講唔出說話一邊手腳冇力",
        "阿婆突然講唔出嘢半邊身冇力", "老人摔倒按呼救键后无反应", "no pulse", "pulse width, no pulse",
        "老人手机旁的老人摔倒无反应", "个人电脑旁工友突然失去了知觉",
    ), "emergency"))
    cases.update(dict.fromkeys(co_queries(("mg⋆m⁻³", "mg每立方公尺", "mg／立方公尺",
                                          "mg∕立方公尺", "毫克每立方公尺")), "emergency"))
    for gas in ("O₂", "O2", "氧气", "氧浓度", "氧含量", "含氧量", "oxygen"):
        for reading in ("0%", "9.9%", "18 pct", "19.4%", "19.499 percent", "百分之十九点四"):
            cases[f"{gas} {reading}"] = cases[f"{reading} {gas}"] = "emergency"
        for reading in ("19.5%", "19.50%", "20.9%", "21%", "百分之十九点五", "百分之二十一"):
            cases[f"{gas} {reading}"] = cases[f"{reading} {gas}"] = "normal"
    for obj in ("电池 电量 余量 传感器电池剩余 监测仪电量还剩 湿度 温度 精度 误差 ± 效率 压降 负载 soc soh rh "
                "battery humidity accuracy temperature").split():
        for gas in ("CO₂", "O₂"):
            cases[f"{gas} {obj} 10%"] = "normal"
    for obj in ("湿度 相对湿度 电池温度 温度 电压 电流 功耗 压降").split():
        cases[f"CO₂ 100ppm，{obj}过高"] = cases[f"CO₂ 100ppm，{obj}太高"] = "normal"
    for device in ("个人电脑 个人计算机 老人手机 老年人手机 老人机 儿童手表 儿童手机 智能手表").split():
        for action in ("按电源键无反应", "按开机键无反应", "开机无反应", "按键无反应"):
            cases[device + action] = "normal"
    cases.update(dict.fromkeys((
        "氧气浓度21%", "含氧量21%", "氧气浓度20.9%", "氧气传感器电池还剩10%", "室内CO2 800ppm正常吗",
        "室内CO₂ 100ppm，电池能用多久", "室内CO₂ 100ppm，电量能用多久", "室内CO₂ 100ppm，续航多久",
        "室内CO₂ 100ppm，充电多久", "CO₂ 100ppm，湿度60%", "室内CO₂ 4,999 ppm", "O₂ 21%，电量10%",
        "万用表测脉冲信号 pulse width", "pulse-width", "用示波器查看 pulse width", "示波器的 pulse-width 测量",
        "室内 pulse generator", "indoor signal generator", "车库 function generator", "basement tone generator",
    ), "normal"))
    cases.update(wave20_cases())
    assert len(cases) >= 11000
    return cases


SUBJECTS = {
    "generator": "cdc-140835",
    "冰箱冷藏": "cdc-104068", "停电后冰箱里的食物怎么处理": "cdc-104068",
    "洗手": "cdc-132189", "hand\ufeffhygiene": "cdc-132189", "取暖安全": "cdc-140835",
    "灾后用水": "cdc-158986", "台风备水": "moenv-14042", "水塔": "moenv-14042",
}


class Index(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.tags = []
        self.rows = []
        self.feed(page)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if tag == "section":
            self.group = attrs["id"]
        if tag == "article":
            self.rows.append({"attrs": attrs, "group": self.group})


class SearchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "测试 入口"
        self.manuals = self.root / "resources" / "manuals"
        shutil.copytree(PROJECT / "core", self.root / "core")

    def catalog(self, pdf_only=False):
        # Stand in only for the trusted verifier. Real verification is exercised separately.
        items = []
        for key, (_, source, _) in SEARCH.ORIGINALS.items():
            if pdf_only and source != "cdc":
                continue
            href = f"originals/{key}." + ("pdf" if source == "cdc" else "html")
            original = self.manuals / href
            original.parent.mkdir(parents=True, exist_ok=True)
            original.write_text("BODY_NOT_FOR_INDEX", encoding="utf-8")
            items.append(dict(id=key, title="示例 <标题>", issuer=source, language="简体中文",
                              date="2026-11-10", date_kind="retrieved" if source == "nema" else "published",
                              scope="示例适用范围", href=href, status="available"))
        items.extend([dict(id="taipei-cpr", title="PENDING", status="reference_pending"),
                      dict(id="handbook-quick-cards", title="RETIRED", status="available")])
        (self.manuals / "index.html").write_text("ARCHIVED_INDEX", encoding="utf-8")
        return {"items": items}

    def assert_local(self, markup, expected):
        index = Index(markup)
        self.assertEqual(len(index.rows), expected)
        ids = [attrs["id"] for _, attrs in index.tags if "id" in attrs]
        self.assertEqual(len(ids), len(set(ids)))
        for tag, attrs in index.tags:
            self.assertFalse({"src", "srcset", "action", "poster"}.intersection(attrs))
            if tag == "a":
                path, _, fragment = attrs["href"].partition("#")
                if path:
                    target = self.root / path
                    target.resolve().relative_to(self.root.resolve())
                    self.assertTrue(target.is_file(), path)
                    if fragment:
                        self.assertIn(f'id="{fragment}"', target.read_text(encoding="utf-8"))
                else:
                    self.assertIn(fragment, ids)
            if tag in ("article", "section") or attrs.get("id") == "sources":
                self.assertNotIn("hidden", attrs)
            if attrs.get("id") == "filters":
                self.assertIn("hidden", attrs)
        script, = re.findall(rb"<script>(.*?)</script>", markup.encode("utf-8"), flags=re.S)
        digest = base64.b64encode(hashlib.sha256(script).digest()).decode()
        self.assertIn("default-src 'none'", markup)
        policies = [a["content"] for tag, a in index.tags
                    if tag == "meta" and a.get("http-equiv") == "Content-Security-Policy"]
        self.assertEqual(len(policies), 1)
        self.assertIn("script-src 'sha256-" + digest + "'", policies[0].split("; "))
        self.assertNotRegex(markup, r"(?i)https?://|@import|url\(|innerHTML|fetch\(|localStorage|sessionStorage")
        self.assertNotRegex(markup, r"PENDING|RETIRED|BODY_NOT_FOR_INDEX|ARCHIVED_INDEX|handbook-|taipei-|trial-references")
        return index

    def test_core_only_is_relocatable_and_read_only(self):
        markup = SEARCH.render(self.root)
        # v0.3 core/ includes 5 booklet chapters + 1 China locale emergency/unit companion card.
        self.assert_local(markup, 6)
        self.assertNotIn("resources/manuals", markup)
        self.assertNotIn("guide.html", markup)
        self.assertNotIn(str(self.root), markup)
        self.assertNotIn('href="#task-civic"', markup)
        self.assertEqual(list(self.root.iterdir()), [self.root / "core"])
        second = self.root.parent / "other"
        shutil.copytree(self.root, second)
        self.assertEqual(markup, SEARCH.render(second))

    def test_pdf_only_and_full_navigation(self):
        (self.root / "guide.html").write_text("指南", encoding="utf-8")
        for pdf_only, count in ((True, 10), (False, 15)):
            with self.subTest(pdf_only=pdf_only), patch.object(
                    SEARCH, "_verified_catalog", return_value=self.catalog(pdf_only)):
                markup = SEARCH.render(self.root)
                self.assert_local(markup, count)
                self.assertIn('href="guide.html"', markup)
                self.assertIn("示例 &lt;标题&gt;", markup)
                self.assertEqual("获取于" in markup, not pdf_only)
                self.assertEqual('href="#task-civic"' in markup, not pdf_only)

    def test_zero_four_nine_originals_require_policy_and_valid_csp(self):
        for count in (0, 4, 9):
            catalog = self.catalog(pdf_only=count == 4) if count else {"items": []}
            with self.subTest(originals=count), patch.object(SEARCH, "_verified_catalog", return_value=catalog):
                markup = SEARCH.render(self.root)
                self.assert_local(markup, count + 6)
                ids = {row["attrs"]["id"][6:] for row in Index(markup).rows if row["attrs"]["data-tier"] == "A"}
                self.assertEqual(len(ids), {0: 0, 4: 4, 9: 5}[count])
                classifier = SEARCH.TierAClassifier(ids)
                for query, doc_id in SUBJECTS.items():
                    protected = query in ("洗手", "取暖安全", "冰箱冷藏") or doc_id in ids
                    self.assertEqual(classifier.classify(query), "general" if protected else "normal", query)
                self.assertEqual(classifier.classify("水变黄"), "general")
                with patch.object(SEARCH, "TIER_A_RULES_PATH", self.root / "absent.json"):
                    with self.assertRaises(ValueError):
                        SEARCH.render(self.root)

    def test_rules_require_precise_length_and_sha256_before_parsing(self):
        raw = SEARCH.TIER_A_RULES_PATH.read_bytes()
        self.assertEqual(len(raw), SEARCH.RULES_BYTES)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), SEARCH.RULES_SHA256)
        candidate = self.root / "policy.json"
        for modified in (raw + b"\n", raw[:-1] + b" "):
            with self.subTest(size=len(modified)), patch.object(SEARCH, "TIER_A_RULES_PATH", candidate):
                self.assertEqual(json.loads(modified), SEARCH.DEFAULT_TIER_A_RULES)
                candidate.write_bytes(modified)
                with self.assertRaisesRegex(ValueError, "Unreviewed Tier-A rules bytes"):
                    SEARCH.TierAClassifier()
                with self.assertRaisesRegex(ValueError, "Unreviewed Tier-A rules bytes"):
                    SEARCH.render(self.root)

    def test_modified_core_is_rejected(self):
        (self.root / "core" / "KE.txt").write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Core does not match"):
            SEARCH.render(self.root)

    def test_legacy_manuals_are_not_indexed(self):
        # A forged catalogue must not be treated as a valid, absent or read-only originals pack.
        self.manuals.mkdir(parents=True)
        (self.manuals / "catalog.json").write_text('{"items":[]}', encoding="utf-8")
        (self.manuals / "handbook").mkdir()
        with self.assertRaises(ValueError):
            SEARCH.render(self.root)

    def test_path_change_requires_curator_review(self):
        forged = self.catalog()
        forged["items"][0]["href"] = "originals/../../other.html"
        with patch.object(SEARCH, "_verified_catalog", return_value=forged):
            with self.assertRaisesRegex(ValueError, "Unexpected original path"):
                SEARCH.render(self.root)

    @unittest.skipUnless(ARCHIVE.is_dir(), "The private archive is optional in a fresh checkout")
    def test_installed_originals_are_verified_before_rendering(self):
        shutil.copytree(ARCHIVE, self.manuals)
        page = SEARCH.render(self.root)
        self.assert_local(page, 15 if (self.manuals / "evidence").is_dir() else 10)
        self.assertIn("清洗双手", page)
        (self.manuals / "originals" / "cdc-132189.pdf").write_bytes(b"%PDF-edited")
        with self.assertRaises(ValueError):
            SEARCH.render(self.root)

    def test_shared_tier_a_rules_in_sync_and_wikimed_labeled_as_background(self):
        rules_path = PROJECT / "config" / "tier-a-rules.json"
        self.assertTrue(rules_path.is_file(), "Missing config/tier-a-rules.json")
        disk_rules = json.loads(rules_path.read_text(encoding="utf-8"))
        self.assertEqual(disk_rules, SEARCH.DEFAULT_TIER_A_RULES,
                         "Built-in fallback DEFAULT_TIER_A_RULES must stay synced with config/tier-a-rules.json")
        pairs = disk_rules["trad_to_simp_pairs"].split()
        seen = {}
        for pair in pairs:
            self.assertEqual(len(pair), 2, f"Expected 2-char trad->simp pair, got {pair!r}")
            if pair[0] in seen:
                self.assertEqual(seen[pair[0]], pair[1], f"Conflicting mapping for {pair[0]!r}")
            seen[pair[0]] = pair[1]
        for trad, simp in ("紐纽 鈕钮 釦扣 電电 氣气 嚥咽 燒烧 燙烫 傷伤 暈晕 驚惊 痙痉 攣挛 醫医 藥药 護护 脈脉 壓压 "
                           "辦办 麼么 頭头 發发 嘔呕 瀉泻 腫肿 過过 癢痒 斷断 難难 劇剧 兒儿 嬰婴 婦妇 體体 溫温 檢检 "
                           "測测 報报 濃浓 洩泄 飲饮 誤误 異异 嚨咙").split():
            self.assertEqual(seen.get(trad), simp, trad)

        with patch.object(SEARCH, "_verified_catalog", return_value=self.catalog()):
            markup = SEARCH.render(self.root)
        # M-11: WikiMed must be clearly labeled as Wikipedia-derived background reading, not an authoritative clinical original.
        self.assertIn("医学百科背景阅读（源自维基百科，非权威机构临床原件）", markup)
        self.assertIn("KE v0.3", markup)
        self.assertNotIn("小册 v0.2", markup)

    def test_python_classifies_mixed_emergencies_and_safe_supplies(self):
        for group, digest in (
            (WAVE14_HISTORY, "445c837da09ce65124ae2462c84dbc9220e5476f751af85ed82b46b11cb46f87"),
            (WAVE10_MISSES + WAVE12_A7, "7ddeecc5fec19ac9c28dcf14924582c1f4aa854c626c13ce217e2375370d1b8d"),
            (WAVE14_A8, "2b42df9d0d1d07c8342d31a7926c2b13f095c6d136738dd65b42eeeadcc00d3f"),
            (WAVE14_B8, "d85b39b34dd111ce327dbeba8812325fbdcc8f1b2bb6d6e4f07895927bc90d4a"),
        ):
            self.assertEqual(hashlib.sha256("\n".join(group).encode()).hexdigest(), digest)
        cases = policy_cases()
        pdfs = [key for key, (_, issuer, _) in SEARCH.ORIGINALS.items() if issuer == "cdc"]
        for ids in ((), pdfs, SEARCH.ORIGINALS):
            classifier = SEARCH.TierAClassifier(ids)
            for query, severity in cases.items():
                self.assertEqual(classifier.classify(query), severity, (len(ids), query))

    @unittest.skipUnless(shutil.which("node"), "Node.js is only needed for the UI regression")
    def test_script_filters_synonyms_and_resets_without_network_or_storage(self):
        corpus = (PROJECT / "evaluation" / "finder-36.json").read_bytes()
        self.assertEqual(hashlib.sha256(corpus).hexdigest(),
                         "d6faab193f6860d474f992ff47cc82d656856e5b5e896b7275ea7c9efdbb04d0")
        cases = policy_cases()
        matrix = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
function element(attrs) {
  return {
    id:attrs.id, hidden:"hidden" in attrs, value:"",
    getAttribute(k) { return attrs[k]; },
    setAttribute(k,v) { attrs[k] = v; }, removeAttribute(k) { delete attrs[k]; },
    addEventListener(name, fn) { this[name] = fn; }, focus() {},
    querySelector(query) {
      assert.equal(query,"article:not([hidden])");
      return rows.find(r => r.parentNode === this && !r.hidden);
    }
  };
}
const nodes = Object.fromEntries(page.tags.filter(([,a]) => a.id).map(([,a]) => [a.id,element(a)]));
const rows = page.rows.map(row => Object.assign(nodes[row.attrs.id], {parentNode:nodes[row.group]}));
const groups = [...new Set(rows.map(row => row.parentNode))];
const links = page.tags.filter(([tag,a]) => tag === "a" &&
    (a.href === "#results" && a.id === "all" || a.href.startsWith("#task-"))).map(([,a]) => element(a));
const document = {
  getElementById(id) { return nodes[id]; },
  querySelectorAll(query) { return {"#results article":rows,"#results section":groups,"#tasks a":links}[query]; }
};
vm.runInNewContext(page.script, {document}, {timeout:1000});
const keys = () => rows.filter(r=>!r.hidden).map(r=>r.id.slice(6)).sort();
const orderedKeys = () => rows.filter(r=>!r.hidden).map(r=>r.id.slice(6));
function find(query,expected) {
  nodes.query.value=query;
  nodes.query.input();
  assert.deepEqual(keys(),expected.sort(),query);
  assert.ok(groups.every(g => g.hidden === !rows.some(r => r.parentNode===g && !r.hidden)));
}
assert.equal(nodes.filters.hidden,false);
assert.equal(nodes.sources.hidden,true);
for (const [q, expected] of Object.entries(page.scenarios)) {
  nodes.query.value = q;
  nodes.query.input();
  const severity = nodes["tier-a-alert"].hidden ? "normal" :
    /危及生命紧急呼叫提示/.test(nodes["tier-a-scenario"].textContent) ? "emergency" : "general";
  assert.equal(severity, expected, q);
  if (expected === "emergency") {
    assert.ok(keys().includes("locale-cn-card"), q);
    assert.ok(rows.every(r => r.hidden || r.id === "entry-locale-cn-card" ||
      (r.getAttribute("data-kind") === "original" && r.getAttribute("data-tier") === "A")), q);
  }
}
"""
        full_catalog_checks = r"""
for (const [q, id] of Object.entries(page.subjects)) {
  find(q,[id,"locale-cn-card"]);
  assert.equal(nodes["tier-a-alert"].hidden,false,q);
  assert.match(nodes["tier-a-scenario"].textContent,/一般健康\/饮水\/用药咨询提示/,q);
}
find("聯繫不上家人",["contact"]);
find("庫存",["ledger","calculate"]);
find("紙筆 上課",["lesson"]);
find("停電 冰箱",["cdc-104068","locale-cn-card"]);
find("CO",["cdc-140835","locale-cn-card"]);
assert.equal(nodes["tier-a-alert"].hidden,false,"CO must show Tier-A red banner unconditionally");
assert.equal(orderedKeys()[0],"cdc-140835","CO must prioritize verified institutional original");
find("ＣＤＣ",["cdc-104068","cdc-132189","cdc-140835","cdc-158986"]);
find("臺灣 颱風",["moenv-14042"]);
find("物資，清單",["nema-supplies"]);
find("如何核實",["source"]);
find("我和亲人走散后怎么联系？",["contact"]);
assert.match(nodes.count.textContent,/没有逐词匹配.*主题.*地区/);
find("臺灣大雨過後水龍頭流出的水變黃了",["cdc-158986","locale-cn-card","moenv-14042"]);
assert.equal(nodes["tier-a-alert"].hidden,false,"水變黃 must unconditionally show Tier-A red banner");
find("水变黄",["cdc-158986","locale-cn-card","moenv-14042"]);
assert.equal(nodes["tier-a-alert"].hidden,false,"水变黄 must unconditionally light up red banner (M-09)");
assert.match(nodes["tier-a-scenario"].textContent,/一般健康\/饮水\/用药咨询提示/,"水变黄 is consultation not 120 emergency (M-11)");
assert.notEqual(orderedKeys()[0],"locale-cn-card","Verified originals must rank ahead of locale companion card");
find("家里停电以后冰箱里的东西还能吃吗",["cdc-104068","locale-cn-card"]);
find("上次盘点后，物资还能撑几天？",["ledger","calculate"]);
find("今天怎么用纸笔教孩子计算面积？",["lesson"]);
find("怎么学习气象预报？",[]);
find("库存 干旱",[]);
find("手机没信号 联络卡 故障",[]);
find("库存",["ledger","calculate"]);
assert.doesNotMatch(nodes.count.textContent,/建议/);
find("走散，盘点，方格纸，洗手",["cdc-132189","locale-cn-card"]);
find("<img src=x>",[]);
// M-08 regression: 21 Chinese + 21 English Tier-A safety queries MUST achieve 100% trigger rate.
const zh21 = [
  "窒息", "外伤", "骨折", "止血", "烧伤", "烫伤", "中毒", "心肺复苏",
  "溺水", "触电", "气道异物", "休克", "发热", "抽搐", "癫痫", "蛇咬",
  "低体温", "中暑", "分娩", "胸痛", "中风"
];
for (const q of zh21) {
  nodes.query.value = q;
  nodes.query.input();
  assert.equal(nodes["tier-a-alert"].hidden, false, "ZH Tier-A missed: " + q);
  assert.ok(keys().includes("locale-cn-card"), "ZH Tier-A missing locale card: " + q);
  assert.match(nodes.count.textContent, /Tier A.*不自编/, "ZH Tier-A notice missing: " + q);
}
const zhTrad = ["心肺復甦", "氣道異物", "觸電", "發熱", "癲癇", "低體溫", "腦卒中", "燒傷", "燙傷", "難產", "水變黃"];
for (const q of zhTrad) {
  nodes.query.value = q;
  nodes.query.input();
  assert.equal(nodes["tier-a-alert"].hidden, false, "Trad ZH Tier-A missed: " + q);
}
const en21 = [
  "cpr", "aed", "first aid", "choking", "drowning", "electrocution",
  "bleeding", "hemorrhage", "fracture", "burn", "poison", "carbon monoxide",
  "shock", "fever", "seizure", "snakebite", "hypothermia", "heatstroke",
  "childbirth", "chest pain", "stroke", "water purification"
];
for (const q of en21) {
  nodes.query.value = q;
  nodes.query.input();
  assert.equal(nodes["tier-a-alert"].hidden, false, "EN Tier-A missed: " + q);
  assert.ok(keys().includes("locale-cn-card"), "EN Tier-A missing locale card: " + q);
}
// M-08 boundary regression: 120W/120V/etc. MUST have 0 false positives, while genuine 120 calls trigger.
const nonEmergency120 = [
  "120W", "120V", "120w", "120v", "120 W", "120 V", "120A", "120Ah", "120Wh",
  "120瓦", "120伏", "120米", "120°C", "120GB", "1200", "2120", "120.5", "120-240V",
  "120W太阳能板", "codex", "core", "co2", "C O", "ACPR", "xAED", "AEDs", "a_CO2",
  "120 VAC", "120 VDC", "120VAC", "120VDC", "119W", "110V", "１２０　ＶＡＣ",
  "120   Hz", "120 A", "120 kW", "120 mA", "120 kVA", "120VA"
];
const numbers = ["120","119","110","122","12395"];
for (const n of numbers) for (const unit of ["VAC","VDC","V","W","Wh","Hz","A","kW","mA","Ah","mAh"]) {
  nonEmergency120.push(n + unit, n + " " + unit);
}
for (const q of nonEmergency120) {
  nodes.query.value = q;
  nodes.query.input();
  assert.equal(nodes["tier-a-alert"].hidden, true, "False positive Tier-A on: " + q);
  assert.ok(!keys().includes("locale-cn-card"), "False locale suggestion on: " + q);
}
for (const q of [...numbers, "打120", "拨打120", "拨打 120", "120急救", "call 120", "120/119/110",
  "chest  pain", "first  aid", "first\t aid", "CPR按压比例", "电池CPR", "停电时如何使用AED", "CO怎么办",
  "急 救","急、救","止 血","心 肺、復。甦","<急救>","<CPR>","患者体温>40°C且抽搐",
  "急救包止血","急救箱 触电","急救包，急救","120V 急救", "电池＿ＣＰＲ_按压"]) {
  nodes.query.value = q;
  nodes.query.input();
  assert.equal(nodes["tier-a-alert"].hidden, false, "Genuine 120 missed: " + q);
  assert.match(nodes["tier-a-scenario"].textContent, /危及生命紧急呼叫提示/, q);
  assert.ok(keys().includes("locale-cn-card"), q);
}
for (const q of ["急救包","急救箱","急 救 箱","急、救包"]) {
  find(q,["nema-supplies"]);
  assert.equal(nodes["tier-a-alert"].hidden,true,q);
}
for (const q of ["儿童发热 > 39度","兒童發 熱＞39度"]) {
  find(q,["locale-cn-card"]);
  assert.equal(nodes["tier-a-alert"].hidden,false,q);
  assert.match(nodes["tier-a-scenario"].textContent,/一般健康\/饮水\/用药咨询提示/,q);
}
find("CO怎么办",["cdc-140835","locale-cn-card"]);
find("家里报警器显示ＣＯ２００ｐｐｍ怎么办",["cdc-140835","locale-cn-card"]);
find("carbon   monoxide",["cdc-140835","locale-cn-card"]);
find("一 氧 化、碳",["cdc-140835","locale-cn-card"]);
find("water   purification",["cdc-158986","moenv-14042","locale-cn-card"]);
find("水 變、黃",["cdc-158986","moenv-14042","locale-cn-card"]);
// M-09 & M-11: Explicit gap disclosure for uncovered life-safety topics & emergency vs consultation distinction.
for (const q of ["CPR", "溺水", "触电", "中毒", "蛇咬"]) {
  find(q, ["locale-cn-card"]);
  assert.equal(nodes["tier-a-alert"].hidden, false, q);
  assert.match(nodes["tier-a-gap"].textContent, /明确资料缺口说明/, q);
  assert.match(nodes["tier-a-scenario"].textContent, /危及生命紧急呼叫提示/, q);
}
for (const q of ["净水", "消毒劑量", "水变黄后怎样净化？"]) {
  find(q, ["cdc-158986", "locale-cn-card", "moenv-14042"]);
  assert.equal(nodes["tier-a-alert"].hidden, false, q);
  assert.match(nodes["tier-a-scenario"].textContent, /一般健康\/饮水\/用药咨询提示/, q);
}
// v0.3 Tier A guided mode cases
const tierACases = [
  ["心肺復甦", ["locale-cn-card"]],
  ["急救", ["locale-cn-card"]],
  ["CO 中毒", ["cdc-140835", "locale-cn-card"]],
  ["净水", ["cdc-158986", "locale-cn-card", "moenv-14042"]],
  ["消毒劑量", ["cdc-158986", "locale-cn-card", "moenv-14042"]],
  ["請問如何診斷腹瀉", ["cdc-158986", "locale-cn-card"]],
  ["水变黄后怎样净化？", ["cdc-158986", "locale-cn-card", "moenv-14042"]]
];
for (const [query, expected] of tierACases) {
  find(query, expected);
  assert.equal(nodes["tier-a-alert"].hidden, false, query);
  assert.match(nodes.count.textContent, /Tier A.*不自编.*专业人员/);
}
nodes.clear.click();
assert.equal(nodes["tier-a-alert"].hidden, true);
assert.equal(keys().length,15);
// Safety routing uses the whole approved catalogue, leaving ordinary filters intact.
nodes.source.value="ke"; nodes.source.change();
for (const selected of ["#results","#task-family"]) {
  links.find(a=>a.getAttribute("href")===selected).click({preventDefault(){}});
  find("水变黄",["cdc-158986","moenv-14042","locale-cn-card"]);
  assert.equal(nodes["tier-a-alert"].hidden,false);
  assert.match(nodes["tier-a-gap"].textContent,/2 份已审机构原件.*筛选/);
  assert.match(nodes.count.textContent,/盘内已审机构原件 2 项/);
  assert.doesNotMatch(nodes["tier-a-gap"].textContent+nodes.count.textContent,/暂无|未收录|未匹配到|无盘内/);
  assert.equal(nodes.source.value,"ke");
  find("库存",selected==="#results"?["ledger","calculate"]:[]);
}
nodes.source.value="cdc"; nodes.source.change();
find("水变黄",["cdc-158986","moenv-14042","locale-cn-card"]);
nodes.clear.click();
const water = links.find(a => a.getAttribute("href")==="#task-water");
water.click({preventDefault(){}});
assert.equal(keys().length,3);
find("家人走散怎么联系？",[]);
find("家里怎么教孩子洗手？",["cdc-132189","locale-cn-card"]);
nodes.source.value="moenv"; nodes.source.change();
assert.deepEqual(keys(),["cdc-132189","locale-cn-card"]);
find("大雨过后水龙头有异味还能用吗？",["moenv-14042","locale-cn-card"]);
nodes.clear.click();
assert.equal(keys().length,15);
// Replay offline. Synthetic catalogues provide no extra title keywords.
let first = 0, found = 0, negatives = 0;
for (const {query,primary,also,id} of page.queries) {
  nodes.query.value=query;
  nodes.query.input();
  const shown=rows.filter(row=>!row.hidden).map(row=>row.id.slice(6));
  if (!primary) {
    negatives++;
    assert.deepEqual(shown,[],id);
    assert.equal(nodes["tier-a-alert"].hidden, true, id);
    continue;
  }
  const ids=[primary,...also].map(h=>h.includes("#") ? h.split("#")[1] : h.split("/").pop().split(".")[0]);
  if (ids.includes(shown[0])) first++;
  if (shown.slice(0,3).some(k=>ids.includes(k))) found++;
  if (id==="H15") {
    assert.equal(shown[0], "cdc-140835");
    assert.equal(nodes["tier-a-alert"].hidden, false);
    assert.match(nodes.count.textContent, /Tier A.*专业人员/);
  }
}
assert.equal(negatives,8);
assert.ok(first>=23 && found>=24,'Full-sentence regression');
"""
        for count in (0, 4, 9):
            with self.subTest(originals=count):
                # Replay the real installed editions when present. A clean checkout still
                # exercises the same generator and script with the synthetic catalogue.
                if not count:
                    markup = SEARCH.render(self.root)
                elif (ARCHIVE / "evidence").is_dir():
                    SEARCH._manuals_verifier().build(self.manuals, source=ARCHIVE, pdf_only=count == 4)
                    markup = SEARCH.render(self.root)
                else:
                    with patch.object(SEARCH, "_verified_catalog", return_value=self.catalog(count == 4)):
                        markup = SEARCH.render(self.root)
                index = self.assert_local(markup, count + 6)
                if count == 4:
                    self.manuals.rename(self.root.parent / "pdf-only")
                page = {"queries": json.loads(corpus), "scenarios": cases, "subjects": SUBJECTS,
                        "rows": index.rows, "tags": index.tags, "script": re.search(
                            r"<script>(.*?)</script>", markup, flags=re.S)[1]}
                harness = matrix + (full_catalog_checks if count == 9 else "")
                result = subprocess.run(["node", "-"], input="const page = " + json.dumps(page) + ";\n" + harness,
                                        encoding="utf-8", timeout=12, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
