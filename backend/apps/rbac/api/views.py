"""导航、超级控制面与受限委派入口；所有写入都调用平台事务服务。"""

from rest_framework.response import Response

from apps.core.api.serializers import IdentityOutput, StrictSerializer
from apps.infra.api.pagination import APIPagination, paginated_response
from apps.rbac.api.base import AuthorizationAPIView, ControlAPIView, ManagementAPIView
from apps.rbac.api.serializers import (
    AccountRolesInput, AuthorizationsInput, DelegationInput, DelegationOutput, ModuleInput, ModuleOutput,
    MemberSearchInput, PermissionOutput, ProtectionInput, RoleCreateInput, RoleMembersInput, RoleOutput, RoleUpdateInput,
)
from apps.rbac.services import authorization, delegated, management
from apps.rbac.services.catalog import set_module_enabled
from apps.rbac.services.policy import for_user
from apps.rbac.services.registry import get_catalog


class MenusView(AuthorizationAPIView):
    """模块关闭或撤销菜单授权后，后续请求立即反映当前结果。"""

    def get(self, request):
        return Response({"menus": for_user(request.user).menus()})


class DelegatedRolesView(ManagementAPIView):
    """独立受限角色列表；服务先约束范围，再逐条执行字段投影。"""
    paginated = True

    def get(self, request):
        pagination = APIPagination()
        page = pagination.paginate_queryset(delegated.roles(actor=request.user), request)
        return pagination.get_paginated_response([
            delegated.role_data(actor=request.user, role_id=target.pk) for target in page
        ])


class DelegatedRoleView(ManagementAPIView):
    """受限详情不复用超级输出序列化器，不暴露编码或完整授权。"""

    def get(self, request, role_id):
        return Response(delegated.role_data(actor=request.user, role_id=role_id))


class DelegatedMembersView(ManagementAPIView):
    """成员与候选共用受限投影；候选模式只由固定路由配置。"""
    paginated = True
    candidates = False

    def get(self, request, role_id):
        pagination = APIPagination()
        rows = delegated.members(actor=request.user, role_id=role_id, candidates=self.candidates)
        page = pagination.paginate_queryset(rows, request)
        return pagination.get_paginated_response([
            delegated.member_data(actor=request.user, role_id=role_id, user=user) for user in page
        ])


def validated(serializer, request):
    """API 只负责结构校验，角色、范围、字段与委派关系由服务检查。"""
    value = serializer(data=request.data)
    value.is_valid(raise_exception=True)
    return value


class RolesView(ControlAPIView):
    """超级控制面分页查看、创建空角色，不通过普通角色动作开放目录读取。"""
    paginated = True

    def get(self, request):
        return paginated_response(management.roles(actor=request.user), request, RoleOutput)

    def post(self, request):
        data = validated(RoleCreateInput, request).validated_data
        role = authorization.create_role(actor=request.user, catalog=get_catalog(), **data)
        return Response(RoleOutput(role).data, status=201)


class RoleView(ManagementAPIView):
    """详情仅超级可读；元信息写入允许受限委派，成功不回显未获读取权的字段。"""
    def get(self, request, role_id):
        return Response(RoleOutput(management.role(actor=request.user, role_id=role_id)).data)

    def patch(self, request, role_id):
        data = validated(RoleUpdateInput, request).validated_data
        authorization.update_role(actor=request.user, catalog=get_catalog(), role_id=role_id, changes=dict(data))
        return Response(status=204)


class ProtectionView(ControlAPIView):
    """保护标记不混入普通元信息编辑入口。"""
    def put(self, request, role_id):
        data = validated(ProtectionInput, request).validated_data
        authorization.set_role_protection(actor=request.user, catalog=get_catalog(), role_id=role_id, **data)
        return Response(status=204)


class AuthorizationsView(ControlAPIView):
    """完整授权配置的读取和原子替换只向超级控制面开放。"""
    def get(self, request, role_id):
        return Response(management.authorizations(actor=request.user, role_id=role_id))

    def put(self, request, role_id):
        data = validated(AuthorizationsInput, request)
        authorization.replace_authorizations(actor=request.user, catalog=get_catalog(), role_id=role_id,
                                             grants=data.rules(), menus=tuple(data.validated_data["menus"]))
        return Response(status=204)


class DelegationsView(ControlAPIView):
    """委派关系查询只读已发布配置，不赋予调用者转授权限。"""
    paginated = True

    def get(self, request, role_id):
        return paginated_response(management.delegations(actor=request.user, role_id=role_id), request, DelegationOutput)


class DelegationView(ControlAPIView):
    """显式配置或回收委派，普通管理员不能修改关系。"""
    def put(self, request, role_id, target_role_id):
        data = validated(DelegationInput, request).validated_data
        authorization.set_delegation(actor=request.user, catalog=get_catalog(), manager_role_id=role_id,
                                     target_role_id=target_role_id, **data)
        return Response(status=204)


class MembersView(ControlAPIView):
    """仅超级账号查看成员最小身份；不暴露密码、内部认证版本或业务资料。"""
    paginated = True

    def get(self, request, role_id):
        return paginated_response(management.members(actor=request.user, role_id=role_id), request, IdentityOutput)


class AccountRolesView(ControlAPIView):
    """账号角色的原子替换限定在超级控制面，业务数据另行授权。"""
    def get(self, request, user_id):
        return Response(management.account_roles(actor=request.user, user_id=user_id))

    def put(self, request, user_id):
        values = validated(AccountRolesInput, request).validated_data
        authorization.replace_account_roles(actor=request.user, catalog=get_catalog(), user_id=user_id, **values)
        return Response(status=204)


class MemberSearchView(ControlAPIView):
    """候选只提供身份字段，每次读取 20 人，额外一行判断能否继续翻页。"""
    def post(self, request, role_id):
        data = validated(MemberSearchInput, request).validated_data
        offset = (data["page"] - 1) * 20
        candidates = management.member_candidates(actor=request.user, role_id=role_id, query=data["query"])
        rows = list(candidates[offset:offset + 21])
        return Response({"results": IdentityOutput(rows[:20], many=True).data, "more": len(rows) > 20})


class RoleMembersBatchView(ManagementAPIView):
    """受权账号原子增减多位成员，只返回实际变更人数。"""
    def post(self, request, role_id):
        data = validated(RoleMembersInput, request).validated_data
        changed = authorization.change_role_members(actor=request.user, catalog=get_catalog(), role_id=role_id, **data)
        return Response({"changed": changed})


class MemberView(ManagementAPIView):
    """增删指定成员依赖实时管理动作和委派，写后不返回账号资料。"""
    def put(self, request, role_id, user_id):
        validated(StrictSerializer, request)
        authorization.assign_role(actor=request.user, catalog=get_catalog(), role_id=role_id, user_id=user_id)
        return Response(status=204)

    def delete(self, request, role_id, user_id):
        validated(StrictSerializer, request)
        authorization.assign_role(actor=request.user, catalog=get_catalog(), role_id=role_id, user_id=user_id, remove=True)
        return Response(status=204)


class ModulesView(ControlAPIView):
    """超级控制面查看模块状态，开关不会授予业务动作。"""
    paginated = True

    def get(self, request):
        return paginated_response(management.modules(actor=request.user), request, ModuleOutput)


class ModuleView(ControlAPIView):
    """调用统一控制锁下的模块启停服务，不接受客户端目录声明。"""
    def patch(self, request, module_code):
        data = validated(ModuleInput, request).validated_data
        set_module_enabled(module_code, data["enabled"], actor=request.user, catalog=get_catalog())
        return Response(status=204)


class PermissionsView(ControlAPIView):
    """只读目录供配置授权使用，HTTP 不开放目录同步或修改。"""
    paginated = True

    def get(self, request):
        return paginated_response(management.permissions(actor=request.user), request, PermissionOutput)
