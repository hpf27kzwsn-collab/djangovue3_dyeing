from unittest.mock import AsyncMock, MagicMock, patch

from asgiref.sync import async_to_sync
from django.core.management import call_command
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.settings import api_settings
from system.models import Users, Dept, Menu, Dictionary, SystemConfig, Role, MenuButton, RoleMenuButtonPermission, MenuField, FieldPermission, DownloadCenter


class SixthAuditTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('init_data',verbosity=0)

    def setUp(self):
        self.user=Users.objects.get(username='superadmin')
        self.client=APIClient()
        self.client.force_authenticate(self.user)

    def test_first_password_empty_and_mismatch_do_not_write_or_count(self):
        original=self.user.password
        for old,password,confirm in [('admin123456','',''),('admin123456','new','other'),('incorrect','new','new')]:
            response=self.client.post('/api/password/first/',{'old_password':old,'new_password':password,'new_password_confirm':confirm},format='json')
            self.assertEqual(response.status_code,400,response.data)
            self.user.refresh_from_db()
            self.assertEqual(self.user.password,original)
            self.assertEqual(self.user.pwd_change_count,0)
        response=self.client.post('/api/password/first/',{'old_password':'admin123456','new_password':' x ','new_password_confirm':' x '},format='json')
        self.assertEqual(response.status_code,200,response.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(' x '))
        self.assertEqual(self.user.pwd_change_count,1)
        response=self.client.post('/api/password/first/',{'old_password':' x ','new_password':'next','new_password_confirm':'next'},format='json')
        self.assertEqual(response.status_code,400,response.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(' x '))

    def test_personal_password_normal_rules(self):
        for new in ['', 'admin123456']:
            response=self.client.post('/api/password/',{'old_password':'admin123456','new_password':new,'new_password_confirm':new},format='json')
            self.assertEqual(response.status_code,400,response.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('admin123456'))
        self.assertEqual(self.user.pwd_change_count,0)
        response=self.client.post('/api/password/',{'old_password':'admin123456','new_password':'new','new_password_confirm':'new'},format='json')
        self.assertEqual(response.status_code,200,response.data)

    def test_password_changes_and_resets_revoke_access_and_refresh(self):
        user = Users.objects.create_user(username='password-rotation', password='before-change')
        client = APIClient()

        def login(username, password):
            response = client.post('/api/login/', {'username': username, 'password': password}, format='json')
            self.assertEqual(response.status_code, 200)
            return response.data['data']

        def access(token):
            return client.get('/api/account/', HTTP_AUTHORIZATION='Bearer ' + token)

        def refresh(token):
            return client.post('/api/token/refresh/', {'refresh': token}, format='json')

        old_release = RefreshToken.for_user(user)
        del old_release[api_settings.REVOKE_TOKEN_CLAIM]
        self.assertEqual(access(str(old_release.access_token)).status_code, 401)
        self.assertEqual(refresh(str(old_release)).status_code, 401)

        admin = login(self.user.username, 'admin123456')
        SystemConfig.objects.filter(parent__key='base', key='default_password').update(value='restored-password')
        current_password = 'before-change'
        changes = [
            ('post', '/api/password/first/', 'after-first'),
            ('post', '/api/password/', 'after-personal'),
            ('post', f'/api/system/user/{user.pk}/reset_password/', 'after-admin'),
            ('put', f'/api/system/user/{user.pk}/reset_to_default_password/', 'restored-password'),
        ]
        for method, endpoint, new_password in changes:
            with self.subTest(endpoint=endpoint):
                tokens = login(user.username, current_password)
                refreshed = refresh(tokens['refresh'])
                self.assertEqual(refreshed.status_code, 200)
                self.assertEqual(access(refreshed.data['access']).status_code, 200)

                if endpoint.startswith('/api/password/'):
                    payload = dict(old_password=current_password, new_password=new_password,
                                   new_password_confirm=new_password)
                    sender = tokens
                else:
                    payload = dict(password=new_password, password_confirm=new_password) if method == 'post' else {}
                    sender = admin
                response = getattr(client, method)(endpoint, payload, format='json',
                                                   HTTP_AUTHORIZATION='Bearer ' + sender['access'])
                self.assertEqual(response.status_code, 200, response.data)
                self.assertEqual(access(tokens['access']).status_code, 401)
                self.assertEqual(access(refreshed.data['access']).status_code, 401)
                self.assertEqual(refresh(tokens['refresh']).status_code, 401)
                self.assertEqual(refresh(refreshed.data['refresh']).status_code, 401)
                new_tokens = login(user.username, new_password)
                self.assertEqual(access(new_tokens['access']).status_code, 200)
                self.assertEqual(refresh(new_tokens['refresh']).status_code, 200)
                self.assertEqual(access(admin['access']).status_code, 200)
                current_password = new_password

    def test_open_message_stream_stops_sending_after_password_change(self):
        user = Users.objects.create_user(username='stream-password', password='before-change')
        tokens = RefreshToken.for_user(user)
        client = APIClient()
        response = client.get('/api/events/', HTTP_ACCEPT='text/event-stream',
                              HTTP_AUTHORIZATION='Bearer ' + str(tokens.access_token))
        self.assertEqual(response.status_code, 200)
        redis = MagicMock()
        redis.__aenter__.return_value = redis
        channel = redis.pubsub.return_value.__aenter__.return_value
        channel.subscribe = AsyncMock()
        channel.get_message = AsyncMock(return_value={'type': 'message'})

        async def receive():
            events = aiter(response.streaming_content)
            self.assertEqual(await anext(events), b'data: {"unread": 0}\n\n')
            user.set_password('after-change')
            await user.asave(update_fields=['password'])
            with self.assertRaises(StopAsyncIteration):
                await anext(events)

        with patch('system.events.Redis.from_url', return_value=redis):
            async_to_sync(receive)()

    @override_settings(STORAGES={'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'}})
    def test_download_bytes_follow_download_center_access_and_owner(self):
        owner = Users.objects.create_user(username='download-owner')
        colleague = Users.objects.create_user(username='other-download-user')
        allowed = Role.objects.create(name='下载测试', key='download-test')
        button = MenuButton.objects.get(value='download_center:list')
        RoleMenuButtonPermission.objects.create(role=allowed, menu_button=button, data_range=3)
        owner.role.add(allowed)
        colleague.role.add(allowed)
        item = DownloadCenter.objects.create(creator=owner, task_status=2, file_name='check.xlsx')
        item.url.save(item.file_name, ContentFile(b'job output'))
        endpoint = f'/api/system/download_center/{item.pk}/content/'
        self.client.force_authenticate(colleague)
        self.assertEqual(self.client.get(endpoint).status_code, 404)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(endpoint).status_code, (401, 403))
        self.assertEqual(self.client.get(item.url.url).status_code, 404)
        self.client.force_authenticate(owner)
        response = self.client.get(endpoint)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response.streaming_content), b'job output')

    def test_role_permissions_write_is_admin_only(self):
        user = Users.objects.create_user(username='role-editor')
        editor = Role.objects.create(name='委派测试角色', key='role-editor')
        user.role.add(editor)
        button = MenuButton.objects.get(value='role:permissions-put')
        RoleMenuButtonPermission.objects.create(role=editor, menu_button=button, data_range=3)
        self.client.force_authenticate(user)
        response = self.client.put(
            f'/api/system/role/{editor.pk}/permissions/',
            {'menus': [], 'buttons': [], 'fields': []}, format='json',
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(RoleMenuButtonPermission.objects.filter(role=editor, menu_button=button).exists())

    def test_dictionary_declared_type_save_and_public_read(self):
        group=Dictionary.objects.create(label='测试',value='sixth-dictionary')
        endpoint='/api/system/dictionary/'
        for value in ['', 'abc']:
            response=self.client.post(endpoint,{'parent':group.pk,'label':'数字','value':value,'type':1},format='json')
            self.assertEqual(response.status_code,400,response.data)
            self.assertIn('value',response.data['data'])
        number=self.client.post(endpoint,{'parent':group.pk,'label':'零','value':'0','type':1},format='json')
        self.assertEqual(number.status_code,200,number.data)
        boolean=self.client.post(endpoint,{'parent':group.pk,'label':'否','value':'false','type':6},format='json')
        self.assertEqual(boolean.status_code,200,boolean.data)
        values=self.client.get('/api/dictionary/',{'key':group.value}).data['data']
        self.assertEqual([row['value'] for row in values],[0.0,False])
        text=Dictionary.objects.create(parent=group,is_value=True,label='文本',value='text')
        response=self.client.patch(f'{endpoint}{text.pk}/',{'type':1},format='json')
        self.assertEqual(response.status_code,400,response.data)
        text.refresh_from_db()
        self.assertEqual(text.type,0)

    def test_business_key_tree_nodes_are_separate_from_selection_value(self):
        parent=Dept.objects.create(name='业务父级',key='business-parent')
        child=Dept.objects.create(name='业务子级',key='business-child',parent=parent)
        item=SystemConfig.objects.create(key='sixth-tree',title='树',form_item_type=13,
            setting={'table':'dept','primarykey':'key','field':'name','treeField':'parent'})
        url=f'/api/system/system_config/{item.pk}/table_data/'
        roots=self.client.get(url,{'parent':'null'}).data['data']
        row=next(row for row in roots if row['key']==parent.key)
        self.assertEqual(row['_tree_id'],parent.pk)
        self.assertTrue(row['has_children'])
        children=self.client.get(url,{'parent':row['_tree_id']}).data['data']
        self.assertEqual(children[0]['key'],child.key)
        selected=self.client.get(url,{'key__in':child.key}).data['data']
        self.assertEqual(selected[0]['id'],child.pk)

    def test_department_default_explicit_root_and_actual_parent_append(self):
        parent=Dept.objects.create(name='父级',key='sixth-parent')
        Dept.objects.create(name='末尾',parent=parent,sort=25)
        self.user.dept=parent;self.user.save(update_fields=['dept'])
        created=self.client.post('/api/system/dept/',{'name':'默认部门','key':'sixth-default'},format='json')
        self.assertEqual(created.status_code,200,created.data)
        row=Dept.objects.get(pk=created.data['data']['id'])
        self.assertEqual((row.parent_id,row.dept_belong_id,row.sort),(parent.pk,row.pk,26))
        root=self.client.post('/api/system/dept/',{'name':'顶级部门','key':'sixth-root','parent':None},format='json')
        self.assertIsNone(root.data['data']['parent'])

    def test_sparse_sort_and_equal_sort_for_both_models(self):
        for entity,model in [('dept',Dept),('menu',Menu)]:
            parent=model.objects.create(name='排序父级')
            items=[model.objects.create(name=str(value),parent=parent,sort=value) for value in [10,20,20,90]]
            response=self.client.post(f'/api/system/{entity}/move_up/',{'id':items[1].pk},format='json')
            self.assertEqual(response.status_code,200,response.data)
            self.assertEqual(list(model.objects.filter(parent=parent).order_by('pk').values_list('sort',flat=True)),[20,10,20,90])
            self.client.post(f'/api/system/{entity}/move_down/',{'id':items[1].pk},format='json')
            self.assertEqual(list(model.objects.filter(parent=parent).order_by('pk').values_list('sort',flat=True)),[10,20,20,90])

    def test_ordinary_department_subtree_creation_stays_visible(self):
        parent=Dept.objects.create(name='普通角色部门',key='scoped-parent')
        role=Role.objects.create(name='部门管理',key='sixth-dept-manager')
        actor=Users.objects.create_user(username='scoped-actor',dept=parent,dept_belong=parent)
        actor.role.add(role)
        for action in ['list','add']:
            RoleMenuButtonPermission.objects.create(role=role,menu_button=MenuButton.objects.get(value=f'dept:{action}'),data_range=1)
        for field in MenuField.objects.filter(model='system.Dept'):
            FieldPermission.objects.create(role=role,field=field)
        self.client.force_authenticate(actor)
        response=self.client.post('/api/system/dept/',{'name':'新下级','key':'scoped-child'},format='json')
        self.assertEqual(response.status_code,200,response.data)
        child=Dept.objects.get(key='scoped-child')
        self.assertEqual(child.parent_id,parent.pk)
        rows=self.client.get('/api/system/dept/').data['data']
        self.assertIn(child.pk,[row['id'] for row in rows])

    def test_menu_parent_catalog_and_qualified_model_metadata(self):
        menu=Menu.objects.create(name='普通叶子',web_path='/sixth-leaf')
        metadata=self.client.get('/api/meta/menu/').data['data']['fields']
        options=next(row for row in metadata if row['key']=='parent')['options']
        self.assertNotIn(menu.pk,[row['value'] for row in options])
        options=next(row for row in self.client.get('/api/meta/column/').data['data']['fields'] if row['key']=='model')['options']
        self.assertIn('system.Post',[row['value'] for row in options])
