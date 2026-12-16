"""Differential SQL and concurrent request-isolation checks for search templates."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from itertools import product
import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.main import app
from app.data.base import Base
from app.data.session import get_session
from app.schemas.categories.models import Category
from app.schemas.products.models import Product
from app.schemas.shops.models import Shop
from app.schemas.users.models import User
from app.services.products import templates


class Captured(Exception): pass


class Capture:
    def scalars(self, statement, params=None):
        self.statement,self.params=statement,params
        raise Captured


def test_template_values_are_not_shared_or_cached():
    a,pa=templates.search_query('private-alpha',shop_id=10,min_price=0,limit=1)
    b,pb=templates.search_query('private-beta',shop_id=11,min_price=5,limit=100)
    assert a is b and pa is not pb
    assert pa['search_fetch']==2 and pb['search_fetch']==101
    pa['search_pattern']='changed'
    assert pb['search_pattern']=='%private-beta%'
    compiled=a.compile(dialect=postgresql.dialect())
    assert compiled.params['search_pattern'] is None
    assert compiled.params['search_shop'] is None
    assert all(value is None for name,value in compiled.params.items() if name.startswith('search_'))
    from sqlalchemy.exc import InvalidRequestError
    with pytest.raises(InvalidRequestError):compiled.construct_params({})
    assert 'private-alpha' not in str(compiled) and 'private-beta' not in str(compiled)
    assert templates._statement.cache_info().maxsize==128


@pytest.mark.parametrize('params',[
    dict(q='Blue%_ Mug'),dict(q="O'Reilly",shop_id=12,min_price=0,max_price=900,in_stock=False),
    dict(q='ظرف ایرانی',category_id=3,sort='price',direction='asc',limit=100),
    dict(q='Needle',category_id=3,shop_id=12,min_price=1,max_price=900,in_stock=True,sort='price',direction='desc'),
])
def test_literal_sql_matches_legacy_builder(monkeypatch,params):
    import importlib
    router=importlib.import_module('app.api.endpoints.v1.products.router')
    monkeypatch.setattr(templates,'enabled',lambda:False)
    capture=Capture()
    with pytest.raises(Captured):router.list_products(request=None,session=capture,**params)
    values={**params};term=values.pop('q')
    statement,binds=templates.search_query(term,**values)
    dialect=postgresql.dialect()
    old=str(capture.statement.compile(dialect=dialect,compile_kwargs={'literal_binds':True}))
    new=str(statement.params(**binds).compile(dialect=dialect,compile_kwargs={'literal_binds':True}))
    assert old==new


def test_template_cache_is_bounded():
    for sort,direction,stock,flags in product(['created_at','price'],['asc','desc'],[None,True,False],product([False,True],repeat=5)):
        category,shop,minimum,maximum,cursor=flags
        templates._statement(sort,direction,category,shop,minimum,maximum,stock,cursor)
    assert templates._statement.cache_info().currsize==128
    templates._statement.cache_clear()


@pytest.mark.skipif(not os.getenv('BASALAM_DATABASE_URL'),reason='requires throwaway PostgreSQL')
def test_concurrent_http_values_filters_and_results_match_legacy(monkeypatch):
    url=make_url(os.environ['BASALAM_DATABASE_URL'])
    if not url.database.startswith('basalam_scenario_smoke_'):pytest.skip('requires generated throwaway database')
    schema='template_test_'+uuid4().hex
    admin=create_engine(url)
    with admin.begin() as conn:conn.exec_driver_sql('CREATE SCHEMA '+schema)
    db=create_engine(url,connect_args={'options':'-csearch_path='+schema+',public'},pool_size=15,max_overflow=0)
    try:
        with db.begin() as conn:Base.metadata.create_all(conn,checkfirst=False)
        with Session(db) as session:
            owners=[User(mobile='09'+str(i+100000000),full_name='Template fixture',password_hash='not-a-login') for i in range(3)]
            session.add_all(owners);session.flush()
            shops=[Shop(owner_id=u.id,name='Template shop',slug='template-'+str(i),status='closed' if i==2 else 'active') for i,u in enumerate(owners)]
            roots=[Category(name='Root '+str(i),slug='root-'+str(i)) for i in range(2)]
            session.add_all(shops+roots);session.flush()
            children=[Category(name='Child '+str(i),slug='child-'+str(i),parent_id=root.id) for i,root in enumerate(roots)]
            inactive=Category(name='Inactive',slug='inactive',parent_id=roots[0].id,is_active=False)
            session.add_all(children+[inactive]);session.flush()
            start=datetime(2026,1,1,tzinfo=timezone.utc)
            for i in range(4300):
                group=0 if i<2100 else 1
                title=('NeedleAlpha' if i<60 else 'Alpha') if group==0 else 'Beta'
                session.add(Product(shop_id=shops[group].id,category_id=children[group].id,title=title+' product '+str(i),description='NeedleAlpha' if i in (1,2) else ('ظرف ایرانی' if i==3 else None),price=10+i%19,stock_quantity=i%3,status='draft' if i%19==0 else 'published',created_at=start+timedelta(seconds=i//2)))
            session.add_all([Product(shop_id=shops[2].id,title='NeedleAlpha Beta',price=1,stock_quantity=9,status='published'),Product(shop_id=shops[0].id,category_id=inactive.id,title='NeedleAlpha inactive category',price=1,stock_quantity=9,status='published')])
            session.commit();shop_ids=[s.id for s in shops];root_ids=[c.id for c in roots]
        def dependency():
            with Session(db) as session:yield session
        app.dependency_overrides[get_session]=dependency
        cases=[dict(q='NeedleAlpha',limit=20),dict(q='Beta',limit=1),dict(q='Alpha',limit=100),dict(q="O'Reilly"),dict(q='ظرف ایرانی'),dict(q='%_product%'),dict(q='NeedleAlpha',shop_id=shop_ids[0],min_price=12,max_price=21,in_stock=True,sort='price',direction='asc'),dict(q='Beta',category_id=root_ids[1],in_stock=False,sort='price',direction='desc'),dict(q='NeedleAlpha',category_id=root_ids[0],direction='asc'),dict(q='Beta',shop_id=shop_ids[2]),dict(q='Alpha',shop_id=shop_ids[0],limit=1),dict(q='Beta',shop_id=shop_ids[1],limit=100),dict(q='Beta',shop_id=shop_ids[0],limit=20),dict(q='Alpha',category_id=root_ids[0],limit=5),dict(q='Beta',category_id=root_ids[1],limit=10),dict(q='Alpha',min_price=10,max_price=15,sort='price',direction='asc',limit=1),dict(q='Beta',min_price=20,max_price=28,sort='price',direction='asc',limit=100)]
        with TestClient(app) as client:
            def pages(params):
                first=client.get('/api/v1/products',params=params);assert first.status_code==200,first.text
                bodies=[first.json()];cursor=bodies[0]['page']['next_cursor']
                if cursor:
                    second=client.get('/api/v1/products',params={**params,'cursor':cursor});assert second.status_code==200,second.text;bodies.append(second.json())
                return bodies
            monkeypatch.setattr(templates,'enabled',lambda:False)
            expected=[pages(params) for params in cases]
            monkeypatch.setattr(templates,'enabled',lambda:True)
            def check(index):
                assert pages(dict(cases[index]))==expected[index]
            # Cold shared shapes and repeated different values, each with its own Session.
            templates._statement.cache_clear()
            with ThreadPoolExecutor(max_workers=8) as executor:list(executor.map(check,[i%len(cases) for i in range(136)]))
            # Cached query structure must still read updated database rows.
            before=pages(dict(q='Beta',limit=1))[0]['data'][0]
            with Session(db) as session:session.get(Product,int(before['id'])).price=987654;session.commit()
            after=pages(dict(q='Beta',limit=1))[0]['data'][0]
            assert after['id']==before['id'] and after['price']==987654
            assert client.get('/api/v1/products',params={'q':'Alpha','min_price':5,'max_price':1}).status_code==422
            assert client.get('/api/v1/products',params={'q':'Alpha','limit':0}).status_code==422
    finally:
        app.dependency_overrides.pop(get_session,None);db.dispose()
        with admin.begin() as conn:conn.exec_driver_sql('DROP SCHEMA '+schema+' CASCADE')
        admin.dispose()


def test_template_experiment_is_explicitly_opt_in(monkeypatch):
    monkeypatch.delenv("BASALAM_SEARCH_TEMPLATES", raising=False)
    assert templates.enabled() is False
    for value in ("1", "true", "YES"):
        monkeypatch.setenv("BASALAM_SEARCH_TEMPLATES", value)
        assert templates.enabled() is True
    for value in ("0", "false", ""):
        monkeypatch.setenv("BASALAM_SEARCH_TEMPLATES", value)
        assert templates.enabled() is False


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("term", ["ab", "a b c", "%__", "74", "آب"])
def test_product_search_rejects_short_patterns_before_database_access(monkeypatch, enabled, term):
    monkeypatch.setattr(templates, "enabled", lambda: enabled)

    def unexpected_query():
        class NoQueries:
            def __getattr__(self, name):
                pytest.fail(f"Invalid search attempted database access: {name}")

        yield NoQueries()

    monkeypatch.setitem(app.dependency_overrides, get_session, unexpected_query)
    with TestClient(app) as client:
        response = client.get("/api/v1/products", params={"q": term})
    assert response.status_code == 422
    assert response.json()["error"]["message"] == "Search must include at least three consecutive letters or digits."
