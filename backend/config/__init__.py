import pymysql

# 在载入 Django 数据库后端前启用纯 Python 驱动。
pymysql.install_as_MySQLdb()
