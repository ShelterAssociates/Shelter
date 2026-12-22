#!/usr/bin/python
# -*- coding: utf-8 -*-
"""The Django Views Page for master app"""
import json
import os
import logging
from django.urls import reverse
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required, permission_required, user_passes_test
from django.template import RequestContext, loader
from django.http import HttpResponse, HttpResponseGone, HttpResponseRedirect, JsonResponse
from django.views.generic import ListView
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.utils.http import url_has_allowed_host_and_scheme
from django.shortcuts import get_object_or_404
from django.views.generic.base import View
from django.shortcuts import render
from django.core.paginator import Paginator, PageNotAnInteger, EmptyPage
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.contenttypes.models import ContentType
from django.contrib.gis import geos
from django.views.decorators.clickjacking import xframe_options_exempt

from master.models import Survey, CityReference, Rapid_Slum_Appraisal, \
    Slum, AdministrativeWard, ElectoralWard, City, \
    WardOfficeContact, ElectedRepresentative, drainage ,SlumTransformationPhase , SlumTransformationImage
from master.forms import ReportForm, Rapid_Slum_AppraisalForm, DrainageForm, LoginForm
from sponsor.landing import in_sponsor_group, is_sponsor, sponsor_landing
from sponsor.models import SponsorProjectDetails
from django.contrib.auth import authenticate, login
from django.contrib.auth import *
from django.contrib.auth.models import User, Group
from component.cipher import *
from component.view3d import can_view_3d
from component.views import HIDE_SBM_CITY_IDS
from component.area_summary import enabled_levels
from component.models import HeatMapLayer
from utils.utils_permission import access_right, has_mastersheet_access
from master import home_insights
from django.contrib.staticfiles import finders
import urllib
import numpy as np
from django.http import Http404
from django.core.exceptions import PermissionDenied
from graphs.models import *
from django.db.models import Avg

logger = logging.getLogger(__name__)

def home_selection(request):
    """The cities and financial year a dashboard request asks for; anything unrecognised falls back to the default."""
    cities = City.objects.select_related("name").order_by("name__city_name")
    mine = home_insights.user_city_ids(request.user)
    default = "mine" if mine else "all"
    chosen = request.GET.get("city", default)
    single_city = None
    if chosen == "mine" and mine:
        city_ids = mine
    elif chosen == "all":
        city_ids = None
    elif chosen in {str(city.id) for city in cities}:
        single_city = int(chosen)
        city_ids = [single_city]
    else:
        chosen, city_ids = default, mine or None
    periods = home_insights.periods()
    wanted = request.GET.get("period", "")
    return {
        "cities": cities,
        "chosen": chosen,
        "single_city": single_city,
        "city_ids": city_ids,
        "has_my_cities": bool(mine),
        "periods": periods,
        "period": next((period for period in periods if period.slug == wanted), periods[0]),
        "can_open_lists": has_mastersheet_access(request.user),
    }


def script_version(path):
    """A number that changes whenever the static file does, so a browser never pairs a new page with an old script."""
    found = finders.find(path)
    return int(os.path.getmtime(found)) if found else 0


@staff_member_required
def index(request):
    """Staff home page: programme insights, aggregates only.

    The page is a frame of placeholder cards. First-screen parts already worked out are sent with it; the script
    fetches the others one by one from `insight_part`, and a part only later slides show when its slide is opened.
    """
    chosen = home_selection(request)
    parts = [
        {"name": part, "template": "home/parts/%s.html" % part,
         "figures": home_insights.cached_part(part, chosen["city_ids"], chosen["period"])}
        for part in home_insights.PARTS if part not in home_insights.LATER_PARTS
    ]
    return render(request, "index.html", dict(
        chosen, site_url="/", title="Programme pulse", parts=parts,
        script_version=script_version("js/home_insights.js")))


@staff_member_required
def insight_part(request, part):
    """The cards of one part of the dashboard for one selection, worked out now if they were not ready."""
    if part not in home_insights.PARTS:
        raise Http404
    chosen = home_selection(request)
    figures = home_insights.part_for(part, chosen["city_ids"], chosen["period"])
    return render(request, "home/parts/%s.html" % part, dict(chosen, figures=figures))


@login_required
def insight_list(request, key):
    """One "Worth a look" list. Household-level, so mastersheet users only, within their own cities."""
    if not has_mastersheet_access(request.user):
        raise PermissionDenied
    if key not in home_insights.GAPS:
        raise Http404
    if request.user.is_superuser:
        city_ids = list(City.objects.values_list("id", flat=True))
    else:
        city_ids = home_insights.user_city_ids(request.user)
    city = request.GET.get("city", "")
    if city in {str(city_id) for city_id in city_ids}:
        city_ids = [int(city)]
    else:
        city = ""
    found = home_insights.gap_rows(key, city_ids)
    return render(request, "home/insight_list.html", {
        "title": found["title"][:1].upper() + found["title"][1:],
        "columns": found["columns"],
        "page": Paginator(found["rows"], 50).get_page(request.GET.get("page")),
        "city": city,
        "limited_to_own_cities": not request.user.is_superuser,
    })

class SurveyListView(PermissionRequiredMixin, ListView):
    """Renders the Survey View template in browser"""
    template_name = 'SurveyListView.html'
    model = Survey
    permission_required = "master.view_survey"
    login_url = "/accounts/login/"

    def get_queryset(self):
        try:
            filter_input = self.kwargs['name']
        except KeyError:
            filter_input = ''
        if filter_input != '':
            object_list = self.model.objects.filter(name__icontains=filter_input)
        else:
            object_list = self.model.objects.all()
        return object_list

class SurveyCreateView(View):
    """Retired: survey add/edit needed KoboToolbox, which is decommissioned."""

    def get(self, request, *args, **kwargs):
        return HttpResponseGone("This endpoint has been retired.")

    post = get

def survey_delete_view(request, survey):
    """Retired: survey deletion was never functional and is no longer offered."""
    return HttpResponseGone("This endpoint has been retired.")

def search(request):
    """Autofill add city form fields based on City ID"""
    sid = request.POST['id']
    cityref = CityReference.objects.get(id=sid)
    data_dict = {
        'city_code': str(cityref.city_code),
        'district_name': str(cityref.district_name),
        'district_code': str(cityref.district_code),
        'state_name': str(cityref.state_name),
        'state_code': str(cityref.state_code),
        }
    return HttpResponse(json.dumps(data_dict),
                        content_type='application/json')

@login_required(login_url="/accounts/login/")
@permission_required("master.view_rapid_slum_appraisal", raise_exception=True)
def rimdisplay(request):
    """Display Rapid Slum Appraisal Records"""
    if request.method=='POST':
        deleteList=[]
        deleteList=request.POST.getlist('selectcheckbox')
        if deleteList :
            for i in deleteList:
                R = Rapid_Slum_Appraisal.objects.get(pk=i)
                R.delete()

    query = request.GET.get("q")
    city_ids = [value for value in request.GET.getlist("city") if value]
    admin_ids = [value for value in request.GET.getlist("admin") if value]
    electoral_ids = [value for value in request.GET.getlist("electoral") if value]
    slum_ids = [value for value in request.GET.getlist("slum") if value]

    R = Rapid_Slum_Appraisal.objects.select_related(
        "slum_name",
        "slum_name__electoral_ward",
        "slum_name__electoral_ward__administrative_ward",
        "slum_name__electoral_ward__administrative_ward__city",
    ).all()

    if city_ids:
        R = R.filter(slum_name__electoral_ward__administrative_ward__city_id__in=city_ids)
    if admin_ids:
        R = R.filter(slum_name__electoral_ward__administrative_ward_id__in=admin_ids)
    if electoral_ids:
        R = R.filter(slum_name__electoral_ward_id__in=electoral_ids)
    if slum_ids:
        R = R.filter(slum_name_id__in=slum_ids)
    if(query):
        R = R.filter(slum_name__name__icontains=query)

    R = R.order_by("slum_name__name")

    selected_city_id = city_ids[0] if city_ids else ""
    selected_admin_id = admin_ids[0] if admin_ids else ""
    selected_electoral_id = electoral_ids[0] if electoral_ids else ""
    selected_slum_id = slum_ids[0] if slum_ids else ""

    city_filter_options = City.objects.select_related("name").order_by("name__city_name")
    admin_filter_options = AdministrativeWard.objects.select_related(
        "city",
        "city__name",
    ).order_by("name")
    electoral_filter_options = ElectoralWard.objects.select_related(
        "administrative_ward",
        "administrative_ward__city",
        "administrative_ward__city__name",
    ).order_by("name")
    slum_filter_options = Slum.objects.select_related(
        "electoral_ward",
        "electoral_ward__administrative_ward",
        "electoral_ward__administrative_ward__city",
        "electoral_ward__administrative_ward__city__name",
    ).order_by("name")

    RA = ""
    paginator = Paginator(R, 20)
    page = request.GET.get('page')
    try:
        RA = paginator.page(page)
    except PageNotAnInteger:
        RA = paginator.page(1)
    except EmptyPage:
        RA = paginator.page(paginator.num_pages)
    return render(
        request,
        'rimdisplay.html',
        {
            'R': R,
            'RA': RA,
            'selected_city_ids': city_ids,
            'selected_admin_ids': admin_ids,
            'selected_electoral_ids': electoral_ids,
            'selected_slum_ids': slum_ids,
            'selected_city_id': selected_city_id,
            'selected_admin_id': selected_admin_id,
            'selected_electoral_id': selected_electoral_id,
            'selected_slum_id': selected_slum_id,
            'selected_city_ids_csv': ','.join(city_ids),
            'selected_admin_ids_csv': ','.join(admin_ids),
            'selected_electoral_ids_csv': ','.join(electoral_ids),
            'selected_slum_ids_csv': ','.join(slum_ids),
            'selected_query': query or '',
            'city_filter_options': city_filter_options,
            'admin_filter_options': admin_filter_options,
            'electoral_filter_options': electoral_filter_options,
            'slum_filter_options': slum_filter_options,
        },
    )

@login_required(login_url="/accounts/login/")
@permission_required("master.view_rapid_slum_appraisal", raise_exception=True)
def rimedit(request,Rapid_Slum_Appraisal_id):
    """Update Rapid Slum Appraisal Record"""
    if request.method == 'POST':
        R = Rapid_Slum_Appraisal.objects.get(pk=Rapid_Slum_Appraisal_id)
        form = Rapid_Slum_AppraisalForm(request.POST or None,request.FILES,instance=R)
        if form.is_valid():
            form.save()
            return HttpResponseRedirect('/admin/sluminformation/rim/display')
    elif request.method=="GET":
        R = Rapid_Slum_Appraisal.objects.get(pk=Rapid_Slum_Appraisal_id)
## Commented the signed URL logic for now because the API sometimes fails to generate signed URLs
## due to Cognito token issues (Unauthorized 401). The token we receive occasionally contains an
## extra appended segment, causing intermittent auth failures — sometimes it works, sometimes it fails.
## We need to slice/clean the Cognito token properly before using it. Until that fix is implemented,
## the signing call is disabled to avoid breaking the image URL.
#
#       # Step 2: changing urls of avni images.
#       fields_to_modify= ['toilet_image_bottomdown1', 'toilet_image_bottomdown2', 'water_image_bottomdown1', 'water_image_bottomdown2', 'waste_management_image_bottomdown1', 'waste_management_image_bottomdown2', 'drainage_image_bottomdown1', 'drainage_image_bottomdown2', 'gutter_image_bottomdown1', 'gutter_image_bottomdown2', 'roads_image_bottomdown1', 'road_image_bottomdown2', 'general_image_bottomdown1', 'general_image_bottomdown2']
#       a = avni_sync()
#       for field in fields_to_modify:
#           value = getattr(R, field)  # Get the field's current value
#           # Modify each field based on type or other logic, only for display
#           if "https://s3.ap-south-1.amazonaws.com/" in str(value):
#               new_link = a.get_image(str(value))
#               setattr(R, field, new_link)
        form = Rapid_Slum_AppraisalForm(instance=R)
    return render(request, 'riminsert.html', {'form': form})

@login_required(login_url="/accounts/login/")
@permission_required("master.view_rapid_slum_appraisal", raise_exception=True)
def rim_select_slum(request):
    """Popup: pick City -> Admin ward -> Electoral ward -> Slum before creating a new RIM entry."""
    return render(request, 'rimselect.html', {})


@login_required(login_url="/accounts/login/")
@permission_required("master.view_rapid_slum_appraisal", raise_exception=True)
def rim_check_exists(request):
    """AJAX: does a Rapid_Slum_Appraisal already exist for this slum?"""
    slum_id = request.POST.get('slum_id')
    data = {'exists': False, 'rim_id': None}
    if slum_id:
        existing = Rapid_Slum_Appraisal.objects.filter(slum_name_id=slum_id).first()
        if existing:
            data['exists'] = True
            data['rim_id'] = existing.id
    return HttpResponse(json.dumps(data), content_type='application/json')


@login_required(login_url="/accounts/login/")
@permission_required("master.view_rapid_slum_appraisal", raise_exception=True)
def riminsert(request):
    """Insert Rapid Slum Appraisal Record"""
    if request.method == 'POST':
        form = Rapid_Slum_AppraisalForm(request.POST, request.FILES)
        if form.is_valid():
            slum = form.cleaned_data['slum_name']
            # server-side guard even if popup was skipped/bypassed
            existing = Rapid_Slum_Appraisal.objects.filter(slum_name=slum).exclude(pk=None).first()
            if existing:
                return HttpResponseRedirect(
                    reverse('master:rimedit', args=[existing.id]) + '?dup=1'
                )
            form.save()
            return HttpResponseRedirect('/admin/sluminformation/rim/display')
    else:
        initial = {}
        slum_id = request.GET.get('slum')
        if slum_id:
            initial['slum_name'] = slum_id
        form = Rapid_Slum_AppraisalForm(initial=initial)
    return render(request, 'riminsert.html', {'form': form})

@staff_member_required
def report(request):
    """ RIM Report Form"""
    form = ReportForm()
    return render(request,'report.html', {'form':form})

@login_required(login_url="/accounts/login/")
def administrativewardList(request):
    """Administrativeward List Display"""
    cid = request.POST['id']
    Aobj = AdministrativeWard.objects.filter(city=cid)
    idArray = []
    nameArray = []
    for i in Aobj:
        nameArray.append(str(i.name))
        idArray.append(i.id)
    data ={}
    data = { 'idArray'  : idArray,
             'nameArray': nameArray
            }
    return HttpResponse(json.dumps(data),content_type='application/json')

@login_required(login_url="/accounts/login/")
def electoralWardList(request):
    """Electoral Ward List"""
    Aid = request.POST['id']
    Eobj = ElectoralWard.objects.filter(administrative_ward=Aid)
    idArray = []
    nameArray = []
    for i in Eobj:
        nameArray.append(str(i.name))
        idArray.append(i.id)
    data ={}
    data = { 'idArray'  : idArray,'nameArray': nameArray }
    return HttpResponse(json.dumps(data),content_type='application/json')

@login_required(login_url="/accounts/login/")
def slumList(request):
    """Slum Ward List"""
    Eid = request.POST['id']
    Sobj = Slum.objects.filter(electoral_ward=Eid)
    idArray = []
    nameArray = []
    for i in Sobj:
        nameArray.append(str(i.name))
        idArray.append(i.id)
    data ={}
    data = { 'idArray' :idArray,'nameArray':nameArray}
    return HttpResponse(json.dumps(data),content_type='application/json')

@staff_member_required
def rimreportgenerate(request):
    """Generate RIM Report"""
    sid = request.POST['Sid']
    SlumObj = Slum.objects.get(id=sid)
    rp_slum_code = str(SlumObj.shelter_slum_code)
    string = settings.BIRT_REPORT_URL + "Birt/frameset?__format=pdf&__report=RIMReport.rptdesign&slum=" + str(rp_slum_code)
    data = {'string': string}
    return HttpResponse(json.dumps(data),content_type='application/json')

@staff_member_required
def drainagereportgenerate(request):
    """Generate RIM Report"""
    sid = request.POST['Sid']
    Fid = request.POST['Fid']
    SlumObj = Slum.objects.get(id=sid)
    rp_slum_code = str(SlumObj.shelter_slum_code)
    rp_xform_title = Fid
    string = settings.BIRT_REPORT_URL + "Birt/frameset?__format=pdf&__report=DrainageReport.rptdesign&slum=" + str(rp_slum_code)
    data ={}
    data = {'string': string}
    return HttpResponse(json.dumps(data),content_type='application/json')


@staff_member_required
def vulnerabilityreport(request):
    """Generate Vulnerability Report """
    string = settings.BIRT_REPORT_URL + "Birt/frameset?__format=pdf&__report=Vulnerability_Report.rptdesign"
    return HttpResponseRedirect(string)

# @xframe_options_exempt
def slummap(request):
    template = loader.get_template('slummapdisplay.html')
    context = {"request":request}
    return render(request, 'slummapdisplay.html', context)

@access_right
def citymapdisplay(request):
    city_dict={}
    city_main={}
    #cipher = AESCipher()

    for c in City.objects.all():
        city_dict={}
        city_dict["name"]= c.name.city_name
        city_dict["id"]= "city::"+c.name.city_name
        city_dict["lat"]= str(c.shape)
        city_dict["bgColor"]= c.background_color
        city_dict["borderColor"]= c.border_color
        city_dict["content"]={}
        city_main.update({str(c.name.city_name) : city_dict })

    return HttpResponse(json.dumps(city_main),content_type='application/json')

@access_right
def slummapdisplay(request,id):
    slum_list=[]
    city_dict={}
    city_main={"content" : {}}
    admin_dict={}
    admin_main={}
    elctrol_dict=dict()
    elctrol_main=dict()
    slum_dict=dict()
    slum_main=dict()
    main_list=[]
    score_dict ={}

    admin_main={}
    for a in AdministrativeWard.objects.filter(city__id=id):
        admin_dict={}
        admin_dict["name"]=a.name
        admin_dict["id"]=a.id
        admin_dict["lat"]= json.loads(a.shape.json)
        admin_dict["info"]=a.description
        admin_dict["bgColor"]=a.background_color
        admin_dict["borderColor"]=a.border_color

        adminwd=WardOfficeContact.objects.filter(administrative_ward = a.id)
        if adminwd :
            admin_dict["wardOfficerName"]=adminwd[0].name
            admin_dict["wardOfficeAddress"]= adminwd[0].address_info
            admin_dict["wardOfficeTel"] = adminwd[0].telephone
        admin_dict["content"]={}
        city_main["content"].update({a.name: admin_dict})

        adminwd_score = QOLScoreData.objects.filter(slum__electoral_ward__administrative_ward__name = a.name)
        """Quality of living scores setion and admin ward wise"""
        section_scores = {}
        if adminwd_score:
            try:
                slum_general = adminwd_score.values_list('general_percentile', flat=True)
                slum_gutter = adminwd_score.values_list('gutter_percentile', flat=True)
                slums_drainage = adminwd_score.values_list('drainage_percentile', flat=True)
                slum_waste = adminwd_score.values_list('waste_percentile', flat=True)
                slum_water = adminwd_score.values_list('water_percentile', flat=True)
                slum_toilet = adminwd_score.values_list('toilet_percentile', flat=True)
                slum_str_n_occup = adminwd_score.values_list('str_n_ocup_percentile', flat=True)
                slum_road = adminwd_score.values_list('road_percentile', flat=True)
                slum_total_all_sections = adminwd_score.values_list('totalscore_percentile', flat=True)
                section_scores = {'total_score': sum(slum_total_all_sections) / len(slum_total_all_sections),
                                  'toilet': sum(slum_toilet)/len(slum_toilet),
                                  'general': sum(slum_general) / len(slum_general),
                                  'str_n_occup': sum(slum_str_n_occup) / len(slum_str_n_occup),
                                  'road': sum(slum_road) / len(slum_road),
                                  'water': sum(slum_water) / len(slum_water),
                                  'waste': sum(slum_waste) / len(slum_waste),
                                  'drainage': sum(slums_drainage) / len(slums_drainage),
                                  'gutter': sum(slum_gutter) / len(slum_gutter)}
            except Exception as e:
                logger.error(e)
        admin_dict['scores'] = section_scores
        admin_dict["content"] = {}
        city_main["content"].update({a.name: admin_dict})

    for e in ElectoralWard.objects.filter(administrative_ward__city__id=id):
        elctrol_dict={}
        elctrol_dict["name"]=e.name
        elctrol_dict["id"]=e.id
        elctrol_dict["lat"]=json.loads(e.shape.json)
        elctrol_dict["info"]=e.extra_info
        elctrol_dict["bgColor"]=e.background_color
        elctrol_dict["borderColor"]=e.border_color

        electrolwd=ElectedRepresentative.objects.filter(electoral_ward = e.id)
        if electrolwd :
            elctrol_dict["wardOfficerName"]=electrolwd[0].name
            elctrol_dict["wardOfficeAddress"]= electrolwd[0].address +" "+electrolwd[0].post_code
            elctrol_dict["wardOfficeTel"] = electrolwd[0].tel_nos

        electrolwd_scores = QOLScoreData.objects.filter(slum__electoral_ward__name = e.name)
        """Quality of living scores setion and ward wise"""
        section_scores = {}
        if electrolwd_scores:
            try:
                slum_general = electrolwd_scores.values_list('general_percentile', flat=True)
                slum_gutter = electrolwd_scores.values_list('gutter_percentile', flat=True)
                slums_drainage = electrolwd_scores.values_list('drainage_percentile', flat=True)
                slum_waste = electrolwd_scores.values_list('waste_percentile', flat=True)
                slum_water = electrolwd_scores.values_list('water_percentile', flat=True)
                slum_toilet = electrolwd_scores.values_list('toilet_percentile', flat=True)
                slum_str_n_occup = electrolwd_scores.values_list('str_n_ocup_percentile', flat=True)
                slum_road = electrolwd_scores.values_list('road_percentile', flat=True)
                slum_total_all_sections = electrolwd_scores.values_list('totalscore_percentile',flat=True)
                section_scores ={'total_score': sum(slum_total_all_sections)/len(slum_total_all_sections),
                                 'toilet': sum(slum_toilet)/len(slum_toilet),
                                 'general':sum(slum_general)/len(slum_general),
                                 'str_n_occup':sum(slum_str_n_occup)/len(slum_str_n_occup),
                                 'road': sum(slum_road)/len(slum_road),
                                 'water': sum(slum_water)/len(slum_water),
                                 'waste':sum(slum_waste)/len(slum_waste),
                                 'drainage': sum(slums_drainage)/len(slums_drainage),
                                 'gutter': sum(slum_gutter)/len(slum_gutter)}
            except Exception as e:
                logger.error(e)
        elctrol_dict['scores'] = section_scores
        elctrol_dict["content"]= {}
        city_main["content"][str(e.administrative_ward.name)]["content"].update({e.name : elctrol_dict })

    for s in Slum.objects.filter(electoral_ward__administrative_ward__city__id=id, status=True):
        slum_dict={}
        slum_dict["name"]=s.name
        slum_dict["id"]=s.id
        slum_dict["lat"]=json.loads(s.shape.json)
        slum_dict["info"]=s.description
        slum_dict["factsheet"]=s.factsheet.url if s.factsheet else ''
        slum_dict["photo"]=s.photo.url if s.photo else ''
        slum_dict["associated"] = s.associated_with_SA
        slum_dict["current_status"] = s.current_status
        city_main["content"]\
        [str(s.electoral_ward.administrative_ward.name)]["content"]\
        [str(s.electoral_ward.name)]["content"].update({s.name : slum_dict })

    for i in QOLScoreData.objects.filter(slum__electoral_ward__administrative_ward__city__id=id):
        """Quality of living scores setion and slum wise"""
        try:
            score_dict = {}
            score_dict['total_score'] = i.totalscore_percentile
            score_dict['road'] = i.road_percentile
            score_dict['water'] = i.water_percentile
            score_dict['waste'] = i.waste_percentile
            score_dict['drainage'] = i.drainage_percentile
            score_dict['gutter'] = i.gutter_percentile
            score_dict['general'] = i.general_percentile
            score_dict['str_n_occup'] = i.str_n_ocup_percentile
            score_dict['toilet'] = i.toilet_percentile
            city_main["content"] \
                [str(i.slum.electoral_ward.administrative_ward.name)]["content"] \
                [str(i.slum.electoral_ward.name)]['content'] \
                [str(i.slum.name)].update({'scores': score_dict})
        except Exception as e:
            pass
    return HttpResponse(json.dumps(city_main),content_type='application/json')

def modelmapdisplay(request):
    """ ftech reference polygon """
    shape = "";
    background_color="";
    modelList=['city','administrativeward','electoralward']
    mid = request.POST['id']
    model=request.POST['model']
    try:
        if model in modelList:
            contenttypeobj=ContentType.objects.get(app_label="master",model=model)
            modelobj=contenttypeobj.get_all_objects_for_this_type(id=mid)
            modelval=modelobj.values()
            shape=str(modelval[0]['shape'])
            background_color=str(modelval[0]['background_color'])
    except:
        shape =""
        background_color=""
    data ={}
    data = {'shape': shape,'background_color':background_color}
    return HttpResponse(json.dumps(data),content_type='application/json')

@login_required(login_url="/accounts/login/")
@permission_required("master.add_drainage", raise_exception=True)
def drainageinsert(request):
    """ RIM Report Form"""
    if request.method == 'POST':
        form = DrainageForm(request.POST,request.FILES)
        if form.is_valid():
            form.save()
            return HttpResponseRedirect('/admin/sluminformation/drainage/display/')
    else:
        form = DrainageForm()
    return render(request,'drainageinsert.html', {'form':form})

@login_required(login_url="/accounts/login/")
@permission_required("master.view_drainage", raise_exception=True)
def drainagedisplay(request):
    """ drainage display List Form"""
    if request.method=='POST':
        deleteList=[]
        deleteList=request.POST.getlist('delete')
        for i in deleteList:
            R = drainage.objects.get(pk=i)
            R.delete()
    query = request.GET.get("q")
    R=""
    RA =""
    if(query):
        R = drainage.objects.filter(slum_name__name__contains=query)
    else:
        R = drainage.objects.all()
    paginator = Paginator(R, 10)
    page = request.GET.get('page')
    try:
        RA = paginator.page(page)
    except PageNotAnInteger:
        RA = paginator.page(1)
    except EmptyPage:
        RA = paginator.page(paginator.num_pages)
    return render(request, 'drainagedisplay.html',{'R':R,'RA':RA})

@login_required(login_url="/accounts/login/")
@permission_required("master.change_drainage", raise_exception=True)
def drainageedit(request,drainage_id):
    if request.method == 'POST':
        d = drainage.objects.get(pk=drainage_id)
        form = DrainageForm(request.POST or None,request.FILES,instance=d)
        if form.is_valid():
            form.save()
            return HttpResponseRedirect('/admin/sluminformation/drainage/display/')
    elif request.method=="GET":
        d = drainage.objects.get(pk=drainage_id)
        form = DrainageForm(instance=d)
    return render(request, 'drainageinsert.html', {'form': form})


@login_required(login_url="/accounts/login/")
def sluminformation(request):
    return render(request,'sluminformation.html')


@login_required(login_url="/accounts/login/")
def cityList(request):
    """city List Display"""
    Cobj = City.objects.all()
    idArray = []
    nameArray = []
    for i in Cobj:
        nameArray.append(str(i.name))
        idArray.append(i.id)
    data ={}
    data = { 'idArray'  : idArray,
             'nameArray': nameArray
            }
    return HttpResponse(json.dumps(data),content_type='application/json')

@staff_member_required
def formList(request):
    """Retired: the KoboToolbox form list database has been decommissioned."""
    return HttpResponseGone("This endpoint has been retired.")


def modelList(request):
    """city adminstravive electrol ward dropdown list"""
    sid = request.POST['id']
    SlumObj = Slum.objects.get(id=sid)
    sname=SlumObj.name
    eid=SlumObj.electoral_ward.id
    ename=str(SlumObj.electoral_ward.name)
    aid=SlumObj.electoral_ward.administrative_ward.id
    aname=str(SlumObj.electoral_ward.administrative_ward.name)
    cid=SlumObj.electoral_ward.administrative_ward.city.id
    cref=CityReference.objects.get(id=SlumObj.electoral_ward.administrative_ward.city.name_id)
    cname=cref.city_name
    data ={}
    data = {
            'sid'  : sid,
            'sname': sname,
            'eid'  : eid,
            'ename': ename,
            'aid' : aid,
            'aname': aname,
            'cid'  : cid,
            'cname': cname
           }
    return HttpResponse(json.dumps(data),content_type='application/json')

@login_required
@user_passes_test(lambda u: u.is_superuser or u.has_perm('master.can_generate_reports') or u.groups.filter(name='sponsor').exists())
def familyrportgenerate(request):
    """Generate RIM Report"""
    sid = request.POST['Sid']
    #Fid = request.POST['Fid']
    houseno = request.POST['HouseNo']
    SlumObj = Slum.objects.get(id=sid)
    rp_slum_code = str(SlumObj.shelter_slum_code)

    project_details = False
    if not request.user.is_superuser and not request.user.has_perm('master.can_generate_reports'):
        project_details = SponsorProjectDetails.objects.filter(slum=SlumObj, sponsor__user=request.user, household_code__contains=int(houseno)).exists()
    else:
        project_details = True
    #rp_xform_title = Fid
    data ={}
    if project_details:
        cipher = AESCipher()
        key = cipher.encrypt(str(rp_slum_code) + '|' + str(houseno) + '|' +  str(request.user.id))
        string = settings.BIRT_REPORT_URL + "Birt/frameset?__format=pdf&__report=FFReport.rptdesign&key=" + urllib.parse.quote_plus(key)
        data = {'string': string}
    else:
        data = {'error':'Not authorized'}
    return HttpResponse(json.dumps(data),content_type='application/json')

def city_wise_map_base64(request, key, slumname = None):
    return city_wise_map(request, key, slumname, False)


def city_wise_map(request, key, slumname=None, flag=True):
    if flag:
        city = key.split('::')[1]
        city = get_object_or_404(City, name__city_name=city)
    else:
        cipher = AESCipher()
        city = cipher.decrypt(key.split('::')[1])
        city = City.objects.get(id=city)

    context = {'can_view_3d': can_view_3d(request.user)}
    if slumname:
        context['slum_name'] = slumname
    if city:
        context['city_id'] = city.id
        context['city_name'] = city.name.city_name
        context['hide_sbm'] = city.id in HIDE_SBM_CITY_IDS
        context['area_summary_levels'] = ",".join(enabled_levels(city.id))
        context['has_heat_map'] = HeatMapLayer.objects.filter(city=city, published=True).exists()
    else:
        context['error'] = "URL incorrect"

    return render(request, 'city_wise_map.html', context)


def login_success(request):
    return_to = ""
    if 'next' in request.GET:
        return_to = request.GET['next']
    if in_sponsor_group(request.user) or is_sponsor(request.user):
        return HttpResponseRedirect(sponsor_landing(request.user))
    else:
        if (request.user.groups.filter(name__in=['ulb']).exists()):
            return HttpResponseRedirect('/city::B5+A2nt050dP4nC55nmuYx9/MPi6RFp2cgBUKxRkedE=')
        elif (request.user.groups.filter(name__in=['MLG']).exists()):
            return HttpResponseRedirect('/city::Mohanlalganj%20City')

    return_to = return_to.strip().replace(" ", "+")
    if return_to and url_has_allowed_host_and_scheme(
        return_to, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return HttpResponseRedirect(return_to)
    elif request.user.is_authenticated and not request.user.is_staff:
        # /admin/ is for staff only and would refuse them.
        return HttpResponseRedirect('/')
    else:
        return HttpResponseRedirect('/admin/')

def user_login(request):
    """
    This is temp function used to navigate all the users using old URL.
    :param request: 
    :return: 
    """
    return HttpResponseRedirect('/accounts/login/')

def dashboard_view(request, key, slumname = None):
    """

    :param request:
    :return:
    """
    city = key.split('::')[1]
    city = get_object_or_404(City, name__city_name=city)
    template = loader.get_template('external_dashboard.html')
    data = {}
    if slumname:
        data['slum_name'] = slumname
    if city:
        data['city_id'] = city.id
        data['city_name'] = city.name.city_name
    else:
        data['error'] = "URL incorrect"
    return render(request, 'external_dashboard.html', data)

def read_files(path):
    with open(path, 'r', encoding='utf-8') as datafile:
        data = json.load(datafile)
        return data

def get_translations(request):
    mr_flag = request.GET.get('mr')
    if mr_flag == '1':
        output = read_files("/srv/Shelter/master/translations/mr_translations.json")
    else:
        output = read_files("/srv/Shelter/master/translations/eng_translations.json")
    return JsonResponse(output)

def rim_factsheet_available(request, slum_id):
    """Whether the public map can show a factsheet for this slum.

    Live RIM only. Archived versions of a re-surveyed slum are reached from the
    reports page, so the map always offers the latest survey and nothing else.
    """
    rim_exists = Rapid_Slum_Appraisal.objects.filter(slum_name_id=slum_id).exists()
    slum_exists = SlumData.objects.filter(slum_id=slum_id).exists()

    return JsonResponse({"available": rim_exists and slum_exists})

def get_slum_transformation_photos(request, slum_id):
    slum = get_object_or_404(Slum, pk=slum_id, current_status='sra')
    photos = SlumTransformationPhase.objects.filter(slum=slum).order_by('month_year').prefetch_related('images')
    
    data = {}
    for p in photos:
        month_year_key = p.month_year.strftime("%B %Y") if p.month_year else "Unknown"

        # ✅ get main image or fallback to first image
        image_url = None
        if p.main_image:
            image_url = request.build_absolute_uri(p.main_image.url)
        else:
            first_image = p.images.all().order_by('priority').first()
            if first_image:
                image_url = request.build_absolute_uri(first_image.image.url)

        data[month_year_key] = {
            "photo_url": image_url,  # ✅ same key
            "description": p.description,
            "coordinates": p.coordinates,
        }

    return JsonResponse({slum_id: data})


def filterMasterList(request):
    """Generic filter API"""
    filter_type = request.POST.get("type")
    city_ids = [value for value in request.POST.getlist("city") if value]
    admin_ids = [value for value in request.POST.getlist("admin") if value]
    electoral_ids = [value for value in request.POST.getlist("electoral") if value]

    if filter_type == "city":
        queryset = City.objects.select_related("name").order_by("name__city_name")
    elif filter_type == "administrative":
        queryset = AdministrativeWard.objects.all()
        if city_ids:
            queryset = queryset.filter(city_id__in=city_ids)
        queryset = queryset.order_by("name")
    elif filter_type == "electoral":
        queryset = ElectoralWard.objects.all()
        if admin_ids:
            queryset = queryset.filter(administrative_ward_id__in=admin_ids)
        if city_ids:
            queryset = queryset.filter(administrative_ward__city_id__in=city_ids)
        queryset = queryset.order_by("name")
    elif filter_type == "slum":
        queryset = Slum.objects.all()
        if electoral_ids:
            queryset = queryset.filter(electoral_ward_id__in=electoral_ids)
        if admin_ids:
            queryset = queryset.filter(electoral_ward__administrative_ward_id__in=admin_ids)
        if city_ids:
            queryset = queryset.filter(electoral_ward__administrative_ward__city_id__in=city_ids)
        queryset = queryset.order_by("name")
    else:
        return JsonResponse({"success": False,"message": "Invalid filter type."}, status=400)

    idArray = []
    nameArray = []
    for obj in queryset:
        idArray.append(obj.id)
        nameArray.append(str(obj.name))

    return JsonResponse({
        "success": True,
        "idArray": idArray,
        "nameArray": nameArray
    })
