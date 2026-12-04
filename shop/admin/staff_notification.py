from django import forms
from django.contrib import admin
from django.db.models import Case, IntegerField, Value, When

from shop.models import StaffNotification


class StaffNotificationForm(forms.ModelForm):
    """ The channels an event can't go by are shown unchecked and can't be changed """

    class Meta:
        model = StaffNotification
        fields = list(StaffNotification.CHANNELS)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            available = self.instance.available()
            for channel in StaffNotification.CHANNELS:
                if channel in self.fields and channel not in available:
                    self.fields[channel].disabled = True
                    self.initial[channel] = False


@admin.register(StaffNotification)
class StaffNotificationAdmin(admin.ModelAdmin):
    """ The fixed list of the events the managers hear of, see StaffNotification; only their channels change """
    form = StaffNotificationForm
    list_display = ['event', *StaffNotification.CHANNELS]
    list_editable = list(StaffNotification.CHANNELS)
    fields = ['event', *StaffNotification.CHANNELS]
    readonly_fields = ['event']

    def get_changelist_form(self, request, **kwargs):
        return StaffNotificationForm

    def get_queryset(self, request):
        order = [When(event=event, then=Value(index)) for index, event in enumerate(StaffNotification.EVENTS)]
        return super().get_queryset(request).order_by(Case(*order, output_field=IntegerField()))

    def changelist_view(self, request, extra_context=None):
        StaffNotification.ensure()
        return super().changelist_view(request, extra_context)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
