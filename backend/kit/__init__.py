# -*- coding: utf-8 -*-
"""
kit —— 平台层公共工具包。

这个包里的东西**不依赖任何业务模块**，也不依赖 Django。
纯 Python 函数 + 纯数据，业务层（apps/*/services）直接 import 使用。

目前的成员：
    money  金额计算（唯一入口，禁止 float）

为什么放在平台层而不是 apps/core/utils：
    金额计算是这个系统里**最不能出错**的一段代码，它必须能被单独测试、
    不加载 Django、不连数据库就能跑。放在这里，`python -m unittest` 直接可用；
    放进 Django app 里就会变成"要不先建库才能测"。

新增 kit 模块的准入条件：
    1. 与业务无关（不知道"员工""薪资"是什么）
    2. 纯函数优先（无 I/O、无全局可变状态）
    3. 必须自带测试
"""

from .money import (
    CENT, ZERO,
    d, round_money,
    add, sub, mul, div,
    sum_money, percent_of, allocate,
    is_zero, fmt,
)

__all__ = [
    "money",
    "CENT", "ZERO",
    "d", "round_money",
    "add", "sub", "mul", "div",
    "sum_money", "percent_of", "allocate",
    "is_zero", "fmt",
]
