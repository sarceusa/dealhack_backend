from django.contrib.admin.views.decorators import staff_member_required
from django.http import JsonResponse
from django.shortcuts import render,get_object_or_404
from .models import ListingReference

def healthz(request):return JsonResponse({'status':'alive'})

@staff_member_required
def reference_list(request):
    examples=ListingReference.objects.all()
    q=request.GET.get('q','').strip()[:80]
    if q: examples=examples.filter(email_subject__icontains=q)
    return render(request,'dealhack/reference_list.html',{'examples':examples[:100], 'q':q})

@staff_member_required
def reference_detail(request,reference_id):
    example=get_object_or_404(ListingReference,reference_id=reference_id)
    return render(request,'dealhack/reference_detail.html',{'example':example,'record':example.data})
