"""使用 Django ORM 的用户及档案数据访问适配器。

具体适配器位于 ``user_db.py``、``student_db.py``、``teacher_db.py`` 和
``admin_db.py``。业务数据库读写应使用 Django ORM；事务由服务层通过
``django.db.transaction`` 管理。
"""
