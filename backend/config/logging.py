"""生产运维日志只保留时间、级别、记录器和异常类型；安全审计仍存数据库。"""

import logging


class OperationalFormatter(logging.Formatter):
    """不格式化任意消息、参数、堆栈和请求对象，防止凭证或字段值泄露。"""

    def format(self, record):
        category = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else 'event'
        return f'{self.formatTime(record)} {record.levelname} {record.name} {category}'
