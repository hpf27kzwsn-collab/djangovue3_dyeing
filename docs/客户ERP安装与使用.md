# 染色 ERP 安装与使用

## 安装

1. 准备 Python 3.14、PostgreSQL，为本系统建立独立数据库和访问账号。将 `database.ini.example` 复制为 `database.ini`，填写数据库名称、账号、密码、地址和端口。
2. 在发布目录中执行 `python -m pip install -r backend/requirements.txt` 安装依赖。
3. 设置 `DJANGO_DEBUG=0`，为本部署设置独立的 `DJANGO_SECRET_KEY`，并在 `DJANGO_ALLOWED_HOSTS` 中配置实际访问的主机名或地址。
4. 首次安装按顺序执行以下命令。升级已有业务库时执行版本对应的数据库迁移和静态资源收集。

   ```powershell
   python backend/manage.py migrate --noinput
   python backend/manage.py init_data
   python backend/manage.py setup_numbering
   python backend/manage.py collectstatic --noinput
   ```

5. 在 `backend` 目录启动 `python -m uvicorn application.asgi:application --host 127.0.0.1 --port 8001`，访问本机的 ERP 地址。局域网部署时由管理员配置监听地址和访问入口。
6. 使用部署管理员交接的初始账号登录，按页面提示修改密码。员工账号、角色、编号规则和附件在系统管理维护。

实时通知和后台导出使用 Redis。启用时配置 `REDIS_URL`，在 `backend` 目录启动 `python -m celery -A application worker --pool=solo`。从部署网关提供公开的站点图片及经授权的附件访问，下载记录从系统内办理。

附件库单文件默认上限为 100 MiB，可用 `DJANGO_ATTACHMENT_UPLOAD_MAX_MB` 按实际业务调整。部署网关的请求体上限应覆盖允许的文件与表单开销。Excel 资料导入使用独立入口。

## 导入资料和录入单据

先导入部门、员工、客户、供应商、物料、单位、仓库、库位、机台和工序等需要的基础资料，再在对应模块导入报价、工艺和路线。各类资料从所属业务页面下载 Excel 模板。

- 新增导入和页面新增共用编号及保存规则。更新模板使用所选资料的主键及填写说明。
- 原值导入保留文件中的字段。重复资料按业务记录逐行导入，关联由本地数据和所选资料确定。
- 染整订单从销售管理选择本地客户、物料和报价。开卡、排产、报工、质检、包装及收发从相应业务模块办理。
- 审核、反审、退回和更正以对应单据页面为准。需要查阅授权范围或下载记录时进入系统管理。
