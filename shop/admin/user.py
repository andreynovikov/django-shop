from django import forms
from django.contrib import admin
from django.contrib.auth import password_validation
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import ReadOnlyPasswordHashField
from django.contrib.admin.views.main import ChangeList
from django.db.models import prefetch_related_objects
from django.utils.translation import gettext_lazy as _

from django_tagulous.admin import TaggedBaseModelAdminMixin
from import_export import resources
from import_export.admin import ExportMixin
from more_admin_filters import DropdownFilter, SimpleDropdownFilter

from shop.models import ShopUser, Tag


class UserCreationForm(forms.ModelForm):
    error_messages = {
        'password_mismatch': _("The two password fields didn't match."),
    }
    password1 = forms.CharField(label=_("Password"),
                                widget=forms.PasswordInput, required=False,
                                help_text='Без пароля пользователь сможет войти только по коду из смс, '
                                          'а технический пользователь не сможет войти совсем')
    password2 = forms.CharField(label=_("Password confirmation"),
                                widget=forms.PasswordInput, required=False,
                                help_text=_("Enter the same password as above, for verification."))

    class Meta:
        model = ShopUser
        fields = '__all__'

    def clean_password2(self):
        password1 = self.cleaned_data.get("password1")
        password2 = self.cleaned_data.get("password2")
        if (password1 or password2) and password1 != password2:
            raise forms.ValidationError(
                self.error_messages['password_mismatch'],
                code='password_mismatch',
            )
        if password1:
            password_validation.validate_password(password1)
        return password2

    def save(self, commit=True):
        user = super(UserCreationForm, self).save(commit=False)
        if self.cleaned_data["password1"]:
            user.set_password(self.cleaned_data["password1"])
        else:
            user.set_unusable_password()
        user.phone_verified = True  # entered by staff
        if commit:
            user.save()
        return user


class UserChangeForm(forms.ModelForm):
    password = ReadOnlyPasswordHashField(help_text=_("Raw passwords are not stored, so there is no way to see "
                                                     "this user's password, but you can change the password "
                                                     "using <a href=\"../password/\">this form</a>."))

    class Meta:
        model = ShopUser
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Permission names include their content type: fetch it with them, as Django's own UserChangeForm does
        user_permissions = self.fields.get('user_permissions')
        if user_permissions:
            user_permissions.queryset = user_permissions.queryset.select_related('content_type')

    def clean_password(self):
        # Regardless of what the user provides, return the initial value.
        # This is done here, rather than on the field, because the
        # field does not have access to the initial value
        return self.initial["password"]

    def clean(self):
        # Addresses and phones staff enter are taken as confirmed, unless staff change the flag themselves
        cleaned_data = super().clean()
        for field, flag in (('email', 'email_verified'), ('phone', 'phone_verified')):
            if field in self.changed_data and flag not in self.changed_data and flag in cleaned_data:
                cleaned_data[flag] = bool(cleaned_data.get(field))
        return cleaned_data


class TagListFilter(SimpleDropdownFilter):
    """
    Customers with a tag, of those that customers have, sorted by name
    """
    title = 'тег'
    parameter_name = 'tag'

    def lookups(self, request, model_admin):
        return [(name, name) for name in Tag.objects.filter(users__isnull=False).distinct().values_list('name', flat=True)]

    def queryset(self, request, queryset):
        if self.value() is not None:
            return queryset.filter(tags__name__iexact=self.value())
        return queryset


class TaggedChangeList(ChangeList):
    """ Fetches the tags of a page's customers in one query """
    def get_results(self, request):
        super().get_results(request)
        self.result_list = list(self.result_list)
        prefetch_related_objects(self.result_list, 'tags')


class ShopUserResource(resources.ModelResource):
    class Meta:
        model = ShopUser
        import_id_fields = ['phone']
        exclude = ('id', 'password', 'groups', 'is_active', 'is_staff', 'is_superuser', 'tags')


class ShopUserAdmin(TaggedBaseModelAdminMixin, ExportMixin, UserAdmin):
    # The forms to add and change user instances
    form = UserChangeForm
    add_form = UserCreationForm

    # The fields to be used in displaying the User model.
    # These override the definitions on the base UserAdmin
    # that reference specific fields on auth.User.
    list_display = ('phone', 'name', 'email', 'discount', 'bonuses', 'tag_list', 'is_staff', 'is_superuser')
    list_filter = (('discount', DropdownFilter), TagListFilter, 'groups', 'is_staff', 'is_superuser', 'phone_verified', 'email_verified')
    # add_fieldsets is not a standard ModelAdmin attribute. UserAdmin
    # overrides get_fieldsets to use this attribute when creating a user.
    add_fieldsets = (
        (None, {
            'fields': ('phone', 'name', 'password1', 'password2')
        }),
    )
    search_fields = ('phone', 'name', 'email', 'tags__name')
    ordering = ('phone', 'name')
    filter_horizontal = ('groups', 'user_permissions')
    # change_list_template = 'admin/change_list_filter_sidebar.html'
    # change_list_filter_template = 'admin/filter_listing.html'
    resource_class = ShopUserResource
    change_form_template = 'loginas/change_form.html'

    def get_changelist(self, request, **kwargs):
        return TaggedChangeList

    @admin.display(description='теги')
    def tag_list(self, obj):
        return obj.tags.get_tag_string()

    def get_fieldsets(self, request, obj=None):
        if not obj:
            return super().get_fieldsets(request, obj)
        fieldsets = [
            (None, {'fields': (('phone', 'phone_verified'), 'password', 'permanent_password')}),
            ('Personal info', {'fields': ('name', 'username', ('email', 'email_verified'), 'postcode', 'city', 'address')}),
            ('Marketing', {'fields': ('discount', 'bonuses', 'tags')}),
            ('Important dates', {'fields': ('last_login',)}),
        ]
        # if obj is None or obj.is_firm:
        #     fieldsets[2][1]['fields'].extend(('firm_address', 'firm_details'))
        if request.user.is_superuser:
            fieldsets.append(('Permissions', {'fields': ('is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions')}))
        return fieldsets


# Now register the new UserAdmin...
admin.site.register(ShopUser, ShopUserAdmin)
