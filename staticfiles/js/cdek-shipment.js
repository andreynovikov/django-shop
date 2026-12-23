'use strict';
/*
 * The popup of an order's CDEK shipment (shop/admin/order_cdek.py, admin/shop/order/cdek.html): the searches of the
 * city and the pickup point, and the price that goes with the chosen tariff.
 */
{
    const $ = django.jQuery;
    const form = document.getElementById('cdek-form');
    const field = (name) => form.elements.namedItem(name);

    const searchError = document.getElementById('cdek-search-error');
    const failed = (response) => {
        searchError.textContent = response?.responseJSON?.error || 'Не удалось загрузить список, попробуйте ещё раз';
    };

    // The destination

    const city = $('#id_city');
    const point = $('#id_point');

    const showMode = () => {
        document.getElementById('cdek-point-row').hidden = field('mode').value === 'door';
    };

    // The points of the city, all of them at once: select2 searches in them by the code and the address
    const loadPoints = () => {
        const code = city.val();
        const chosen = point.val();
        if (!code) {
            return;
        }
        $.getJSON(form.dataset.points, {city: code}).done((data) => {
            if (city.val() !== code) {
                return;  // another city has been chosen meanwhile
            }
            searchError.textContent = data.results.length ? '' : 'В этом городе нет подходящих пунктов выдачи';
            for (const {id, text} of data.results) {
                if (id !== chosen) {
                    point.append(new Option(text, id));
                }
            }
        }).fail(failed);
    };

    city.select2({
        language: 'ru',
        minimumInputLength: 2,
        ajax: {
            url: form.dataset.cities,
            delay: 250,
            data: (params) => ({q: params.term}),
            error: (response) => {
                if (response.statusText !== 'abort') {  // the search goes on with another letter
                    failed(response);
                }
            },
        },
    }).on('select2:select', (event) => {
        field('city_name').value = event.params.data.text;
        field('point_name').value = '';
        point.empty().append(new Option('', '')).trigger('change');
        loadPoints();
    });

    point.select2({language: 'ru', placeholder: 'Выберите пункт'}).on('select2:select', (event) => {
        field('point_name').value = event.params.data.text;
    });

    for (const radio of form.querySelectorAll('input[name=mode]')) {
        radio.addEventListener('change', showMode);
    }
    showMode();
    loadPoints();

    // The tariff

    form.addEventListener('change', (event) => {
        if (event.target.name === 'tariff' && event.target.dataset.price) {
            field('delivery_price').value = event.target.dataset.price;
        }
    });
}
