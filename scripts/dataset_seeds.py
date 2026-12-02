"""数据集采集的种子：按歌曲类别整理的代表性歌名（凭记忆整理，个别可能不准，搜不到会被自然跳过）。

每个类别的 scripts 声明「下一轮查询」允许的文字（cjk 汉字 / kana 假名 / hangul 韩文 / latin 字母），None 表示不限。
用来防止雪球漂移（比如粤语类被酷狗模糊匹配带到英文棒球歌上）。

每个类别约 20 首种子，雪球式扩展到每类 300~500 条。设备面向 3~8 岁儿童，所以儿童相关类别占比较高。
"""

from typing import Dict, List

CATEGORIES: Dict[str, Dict[str, object]] = {  # scripts: tuple | None
    "pop_classic": {
        "scripts": ("cjk",),
        "name": "华语经典流行",
        "seeds": ["晴天", "七里香", "小幸运", "突然好想你", "倔强", "后来", "红豆", "童话", "十年", "北京北京",
                  "稻香", "简单爱", "告白气球", "演员", "体面", "平凡之路", "光年之外", "泡沫", "夜曲", "我怀念的",
                  "小城故事", "甜蜜蜜", "恰似你的温柔", "月亮代表我的心"],
    },
    "cantonese": {
        "scripts": ("cjk",),
        "name": "粤语经典",
        "seeds": ["海阔天空", "光辉岁月", "富士山下", "红日", "倩女幽魂", "笑看风云", "上海滩", "偏偏喜欢你", "当年情",
                  "爱情陷阱", "活着viva", "约定", "千千阙歌", "容易受伤的女人", "一生所爱", "喜帖街", "月半小夜曲", "岁月如歌"],
    },
    "oldies_cn": {
        "scripts": ("cjk",),
        "name": "老歌怀旧（80、90 年代）",
        "seeds": ["童年", "同桌的你", "橄榄树", "外婆的澎湖湾", "明天会更好", "把根留住", "涛声依旧", "烟雨濛濛", "朋友",
                  "一剪梅", "笨小孩", "潇洒走一回", "心太软", "吻别", "爱江山更爱美人", "其实你不懂我的心", "冬天里的一把火",
                  "让我欢喜让我忧", "掌心", "爱如潮水"],
    },
    "rock_folk": {
        "scripts": ("cjk",),
        "name": "摇滚与民谣",
        "seeds": ["怒放的生命", "春天里", "南山南", "成都", "董小姐", "理想", "一无所有", "花房姑娘", "光阴的故事", "蓝莲花",
                  "当你老了", "斑马斑马", "山丘", "安和桥", "夜空中最亮的星", "无地自容", "传奇", "飞得更高", "像梦一样自由", "我的未来不是梦"],
    },
    "viral": {
        "scripts": ("cjk",),
        "name": "网络热歌与抖音",
        "seeds": ["学猫叫", "起风了", "孤勇者", "无人之岛", "爱你", "野狼disco", "荷塘月色", "我的楼兰", "世界这么大还是遇见你",
                  "纸短情长", "说散就散", "少年", "消愁", "像我这样的人", "大鱼", "一路生花", "芒种", "可惜没如果", "红色高跟鞋", "孤独患者"],
    },
    "guofeng": {
        "scripts": ("cjk",),
        "name": "古风与国风",
        "seeds": ["红昭愿", "离人愁", "琴师", "牵丝戏", "半壶纱", "如愿", "本草纲目", "菊花台", "东风破", "青花瓷",
                  "清明雨上", "九九八十一", "赤伶", "探窗", "山外小楼夜听雨", "无羁", "绿罗裙", "西楼别序"],
    },
    "ost_cn": {
        "scripts": ("cjk",),
        "name": "影视金曲",
        "seeds": ["千年等一回", "好汉歌", "敢问路在何方", "枉凝眉", "滚滚长江东逝水", "难忘今宵", "沧海一声笑", "一个人",
                  "当爱已成往事", "我的歌声里", "因为爱情", "如果爱", "听海", "追梦赤子心", "千里之外", "滚滚红尘", "渴望", "山楂树之恋"],
    },
    "kids_cn": {
        "scripts": ("cjk",),
        "name": "中文儿歌童谣",
        "seeds": ["采蘑菇的小姑娘", "小星星", "两只老虎", "小兔子乖乖", "小燕子", "数鸭子", "世上只有妈妈好", "我爱我的小绵羊",
                  "找朋友", "拔萝卜", "丢手绢", "小毛驴", "小白兔白又白", "粉刷匠", "虫儿飞", "卖报歌", "娃哈哈", "让我们荡起双桨",
                  "小螺号", "种太阳", "春天在哪里", "小蝌蚪找妈妈", "新年好"],
    },
    "cartoon_cn": {
        "scripts": ("cjk",),
        "name": "动画片主题曲",
        "seeds": ["葫芦娃", "黑猫警长", "蓝精灵", "喜羊羊与灰太狼", "熊出没", "小猪佩奇", "汪汪队立大功", "超级飞侠", "海底小纵队",
                  "巴啦啦小魔仙", "铁臂阿童木", "哆啦A梦", "樱桃小丸子", "蜡笔小新", "数码宝贝", "宝莲灯", "大头儿子和小头爸爸", "猫和老鼠"],
    },
    "kids_en": {
        "scripts": ("latin",),
        "name": "英文儿歌",
        "seeds": ["Twinkle Twinkle Little Star", "Baa Baa Black Sheep", "Happy Birthday", "Old MacDonald Had a Farm",
                  "Head Shoulders Knees and Toes", "If You're Happy and You Know It", "The Wheels on the Bus", "Row Row Row Your Boat",
                  "ABC Song", "Itsy Bitsy Spider", "London Bridge Is Falling Down", "Jingle Bells", "Mary Had a Little Lamb",
                  "Five Little Monkeys", "Hickory Dickory Dock", "Humpty Dumpty", "Baby Shark", "Johny Johny Yes Papa", "Do-Re-Mi"],
    },
    "animation_movie": {
        "scripts": ("latin",),
        "name": "动画电影金曲",
        "seeds": ["Let It Go", "How Far I'll Go", "Under the Sea", "Hakuna Matata", "Can You Feel the Love Tonight", "A Whole New World",
                  "Remember Me", "You've Got a Friend in Me", "Beauty and the Beast", "Circle of Life", "Colors of the Wind",
                  "Into the Unknown", "We Don't Talk About Bruno", "Part of Your World", "Zero to Hero", "Try Everything"],
    },
    "en_pop": {
        "scripts": ("latin",),
        "name": "英文流行经典",
        "seeds": ["Yesterday", "Hotel California", "Imagine", "Shape of You", "Someone Like You", "Hello", "Let Her Go", "Perfect",
                  "All of Me", "See You Again", "Counting Stars", "Take Me to Church", "Billie Jean", "Thriller", "Bohemian Rhapsody",
                  "Hey Jude", "Let It Be", "Yesterday Once More", "My Heart Will Go On", "I Will Always Love You", "Careless Whisper",
                  "Take Me Home Country Roads", "Despacito", "Faded", "Blinding Lights"],
    },
    "jp_anime": {
        "scripts": ("cjk", "kana", "latin"),
        "name": "日语与动漫歌曲",
        "seeds": ["千本樱", "红莲华", "残酷天使的行动纲领", "前前前世", "打上花火", "夜に駆ける", "天空之城", "龙猫", "一直一直",
                  "世界的约定", "Butter-Fly", "炎", "アイドル", "One more time One more chance", "Lemon", "糖果屋", "只要你还在我身边"],
    },
    "kpop": {
        "scripts": ("latin", "hangul"),
        "name": "韩语流行",
        "seeds": ["Gangnam Style", "Dynamite", "Gee", "Sorry Sorry", "Fantastic Baby", "Bang Bang Bang", "Fire", "Love Dive",
                  "Hype Boy", "Super Shy", "Butter", "Boy With Luv", "Ddu-du Ddu-du", "Kill This Love", "Psycho", "Tell Me", "Nobody"],
    },
    "instrumental": {
        "scripts": None,
        "name": "纯音乐与钢琴曲",
        "seeds": ["梦中的婚礼", "致爱丽丝", "卡农", "River Flows in You", "月光奏鸣曲", "少女的祈祷", "Kiss the Rain", "Summer",
                  "菊次郎的夏天", "秋日私语", "水边的阿狄丽娜", "土耳其进行曲", "梁祝", "二泉映月", "春江花月夜", "渔舟唱晚", "高山流水",
                  "命运交响曲", "欢乐颂", "蓝色多瑙河", "天鹅湖", "四季"],
    },
    "folk_traditional": {
        "scripts": ("cjk",),
        "name": "民歌与戏曲",
        "seeds": ["茉莉花", "康定情歌", "在那遥远的地方", "在希望的田野上", "草原之夜", "敖包相会", "天路", "青藏高原", "好运来",
                  "贵妃醉酒", "苏三起解", "天仙配", "十八相送", "沂蒙山小调", "我是一个兵", "走西口"],
    },
    "story_audiobook": {
        "scripts": ("cjk",),
        "name": "儿童故事与有声书",
        "seeds": ["西游记", "三字经", "睡前故事", "安徒生童话", "格林童话", "十万个为什么",
                  "成语故事", "唐诗三百首", "弟子规", "小王子"],
    },
    "red_songs": {
        "scripts": ("cjk",),
        "name": "红歌与军旅",
        "seeds": ["我和我的祖国", "歌唱祖国", "没有共产党就没有新中国", "东方红", "我爱你中国", "中国人", "精忠报国", "当兵的人",
                  "团结就是力量", "十五的月亮", "血染的风采", "英雄赞歌", "我的中国心", "爱我中华", "少年中国说", "红星闪闪"],
    },
    "festival": {
        "scripts": None,
        "name": "节日与喜庆",
        "seeds": ["恭喜发财", "财神到", "常回家看看", "生日快乐", "但愿人长久", "铃儿响叮当", "平安夜",
                  "Last Christmas", "All I Want for Christmas Is You", "过年好", "拜年", "春节序曲", "祝福", "迎春花"],
    },
    "lullaby": {
        "scripts": None,
        "name": "摇篮曲与哄睡",
        "seeds": ["摇篮曲", "宝贝宝贝", "睡吧睡吧我亲爱的宝贝", "月亮船", "小夜曲", "Brahms Lullaby", "Lullaby", "小宝贝", "安睡",
                  "月亮河", "晚安曲", "星空", "小星星变奏曲", "摇篮曲 勃拉姆斯", "哄睡"],
    },
    "dance": {
        "scripts": ("cjk",),
        "name": "广场舞与舞曲",
        "seeds": ["小苹果", "最炫民族风", "套马杆", "酒醉的蝴蝶", "爱情买卖", "站在草原望北京", "青春修炼手册", "走天涯", "吉特巴",
                  "拉丁", "恰恰", "伦巴", "慢三", "慢四"],
    },
    "taiwanese": {
        "scripts": ("cjk",),
        "name": "闽南语歌曲",
        "seeds": ["爱拼才会赢", "浪子回头", "向前走", "舞女", "家后", "心事谁人知", "酒后的心声", "秋风夜雨", "孤女的愿望", "望春风"],
    },
}


def all_seed_titles() -> List[str]:
    return [t for c in CATEGORIES.values() for t in c["seeds"]]  # type: ignore[union-attr]
